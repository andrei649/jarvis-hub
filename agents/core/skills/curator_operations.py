"""Governed local curator operations (H027).

Every effect is bound to a fresh preview, an owner decision and a live kernel
decision.  State and recovery data live in the runtime profile, never in the
shipped skills tree.  Read and preview do not create files.

H604/H347 — a pass (``run``, nightly or asked for, and ``prune``) can be read and
undone afterwards. A skill folder is moved whole or not at all: one that another program
holds stays where it is and is named. The preview names each skill it would retire and why, and each it
leaves alone and why. Before the first change it writes a verified snapshot of the
managed skills; without one nothing changes. The journal, the archive row, the
``reports/<id>/`` folder (``run.json`` and ``REPORT.md``) and the signed intent log keep
the reason of every retirement. Rolling a pass back by its journal id puts the skills
back from the archive, or from the snapshot when the archive no longer holds them or the
pass was cut short: all of them, or none when one cannot come back. A skill that comes
back starts a new idle clock, so the next night does not retire it again. That undo is
final: retiring the skill again is a new act, never the undo of an undo.

Adapted from hermes-agent curator operation semantics (Nous Research, MIT;
see LICENSES/hermes-agent-MIT.txt). The storage and authority binding here are
Nerva specific.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import tarfile
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import archive_safe
from . import mutation_ledger, references, switches
from .curator_report import consolidation_renames, report_markdown
from .signing import source_snapshot
from .usage import (
    ORIGIN_AGENT,
    ORIGIN_IMPORT,
    STATE_ACTIVE,
    STATE_ARCHIVED,
    STATE_STALE,
    latest_activity_at,
)

logger = logging.getLogger("jarvis.skills.curator")

READ_VIEWS = ("status", "usage", "list-unmanaged", "list-archived", "ledger", "backups", "reports", "report")
MUTATIONS = ("run", "pause", "resume", "pin", "unpin", "adopt", "restore", "archive", "prune", "backup", "rollback", "purge")
_TARGET_OPS = {"pin", "unpin", "adopt", "archive"}
#: What a skill's own run leaves beside it (``__pycache__``) is part of its bytes and is
#: captured; a checkout or an installed dependency tree is not, and refuses the snapshot.
_FILE_EXCLUDES = {".git", "node_modules", ".venv", "venv",
                  "PENDING_REVIEW", "ACQUIRED_SANDBOX_ONLY", "EXTERNAL_SOURCE"}
_MAX_JSON = 4 * 1024 * 1024
_MAX_FILES = 4096
_MAX_BYTES = 64 * 1024 * 1024
#: The snapshots a pass takes by itself and the reports it writes are kept this many deep.
#: A backup the owner asked for, or one a purge or a rollback needs, is never dropped.
_PASS_SNAPSHOTS = 10
_REPORTS = 200
_PASSES = frozenset({"run", "prune"})
_RETIRES = _PASSES | {"archive"}
_UNDOABLE = _RETIRES | {"restore", "pin", "unpin", "pause", "resume", "adopt", "purge", "rollback"}
#: What the owner reads on a target but does not decide: it may move (a day passes) between
#: the review and the decision without changing what is done.
_SHOWN_ONLY = frozenset({"age_days", "reason"})
#: Folders on their way in or out of a skills or archive folder. The skill sits one level
#: below, so no discovery ever loads one; what is left of them is deleted by the next act.
_MOVING = ".curator-moving-"
#: Refusals of an undo the owner can clear, so it is still offered; the preview says which.
_CLEARABLE = frozenset({"destination_occupied", "folder_in_the_way", "pinned", "source_referenced",
                        "source_switched_off"})
_PUBLIC_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
#: What the journal keeps of an applied act, for undoing it.
_RECEIPT = frozenset({"archive_ids", "backup_id", "archived", "stale", "prior_usage", "prior_paused", "prior_run", "undo",
                      "removed_archives", "restored_identity", "snapshot_id", "passes"})


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _plan_fingerprint(plan: dict) -> str:
    """The identity of what a plan does: its targets, bytes and actions, not its wording."""
    return _fingerprint({**{key: plan[key] for key in ("operation", "args", "state_revision")},
                         "targets": [{k: v for k, v in item.items() if k not in _SHOWN_ONLY}
                                     for item in plan["targets"]]})


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _NothingChanged(ValueError):
    """The act did not happen, or was put back whole: the library is as it was."""

    code = "rollback_failed"
    said = "nothing was changed: the skills could not all be put back"


class _SnapshotRefused(_NothingChanged):
    """The library could not be saved before a pass: the pass changes nothing."""

    code = "snapshot_failed"
    said = "nothing was changed: the library could not be saved first"


class _NotMoved(_NothingChanged):
    """A folder could not be moved (open in another program, a read-only parent, no room).
    It is whole where it was, and nothing of it is anywhere else."""

    code = "folder_in_use"
    said = "nothing was changed: the skill's folder could not be moved"

    def __init__(self, reason: str = "folder_in_use"):
        super().__init__(reason)


def _refusal(exc: Exception) -> str:
    """A refusal's own reason word; anything else (an unreadable file, a parser) is not shown."""
    return str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[a-z][a-z_]{0,79}", str(exc)) else "state_unavailable"


def _public_token(value: Any) -> str:
    return value if isinstance(value, str) and _PUBLIC_TOKEN.fullmatch(value) else "unavailable"


def _identity(path: Path) -> list[int]:
    if path.is_symlink() or not path.is_dir():
        raise ValueError("source_unavailable")
    info = path.stat(follow_symlinks=False)
    return [info.st_dev, info.st_ino]


def _tree_revision(path: Path) -> str:
    """Bind source bytes and control metadata, including signatures, to an archive."""
    snap = source_snapshot(path)
    controls = {}
    modes = {}
    for item in snap.files:
        candidate = path / item.relative_path
        mode = stat.S_IMODE(candidate.stat(follow_symlinks=False).st_mode)
        if mode & ~0o777:
            raise ValueError("source_unsafe_mode")
        modes[item.relative_path] = mode
    for name in ("SKILL.sig", "OWNER_APPROVED_IN_PROCESS", "EXTERNAL_SOURCE",
                 "PENDING_REVIEW", "ACQUIRED_SANDBOX_ONLY"):
        candidate = path / name
        if candidate.exists() or candidate.is_symlink():
            if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size > 256 * 1024:
                raise ValueError("archive_unavailable")
            mode = stat.S_IMODE(candidate.stat(follow_symlinks=False).st_mode)
            if mode & ~0o777:
                raise ValueError("source_unsafe_mode")
            controls[name] = {"sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(), "mode": mode}
    return _fingerprint({"source": snap.fingerprint, "modes": modes, "controls": controls})


def _holds(folder: Path, revision: str | None) -> bool:
    """Whether *folder* is a skill of exactly these bytes, modes and control files."""
    try:
        return folder.is_dir() and not folder.is_symlink() and _tree_revision(folder) == revision
    except (OSError, ValueError):
        return False


def _files_of(folder: Path) -> dict[str, str]:
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in folder.rglob("*") if path.is_file()}


def _only_remains(folder: Path, files: dict[str, str]) -> bool:
    """Whether *folder* holds nothing but bytes that *files* (relative path to sha256) has too,
    or that Python wrote by itself: clearing it loses nothing."""
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        for path in folder.rglob("*"):
            relative = path.relative_to(folder)
            if path.is_symlink():
                return False
            if path.is_dir() or (path.suffix == ".pyc" and path.parent.name == "__pycache__"):
                continue
            if not path.is_file() or files.get(relative.as_posix()) != hashlib.sha256(path.read_bytes()).hexdigest():
                return False
        return True
    except OSError:
        return False


def _set_aside(folder: Path) -> Path:
    """Take a folder out of its place in one step, whole; ``OSError`` when it cannot be."""
    aside = folder.parent / f"{_MOVING}{uuid.uuid4().hex[:16]}"
    aside.mkdir(mode=0o700)
    try:
        os.rename(folder, aside / folder.name)
    except OSError:
        with contextlib.suppress(OSError):
            aside.rmdir()
        raise
    return aside


def _discard(folder: Path) -> bool:
    """Delete a folder, or leave it whole and say ``False``: never half of one under its name."""
    try:
        aside = _set_aside(folder)
    except OSError:
        return False
    shutil.rmtree(aside, ignore_errors=True)
    return True


def _copy_tree(source: Path, dest: Path) -> None:
    """Copy a skill folder; *dest* appears whole and verified, or not at all."""
    revision = _tree_revision(source)
    staged = dest.parent / f"{_MOVING}{uuid.uuid4().hex[:16]}"
    try:
        staged.mkdir(mode=0o700)
        shutil.copytree(source, staged / dest.name, symlinks=True)
        if not _holds(staged / dest.name, revision):
            raise ValueError("source_drifted")
        os.rename(staged / dest.name, dest)
    finally:
        shutil.rmtree(staged, ignore_errors=True)


def _move_tree(source: Path, dest: Path, *, keep: bool = False) -> bool:
    """Move a skill folder whole, or raise with *source* as it was.

    ``shutil.move`` copies and then empties the source when a rename is refused; a folder
    another program holds, or one in a read-only parent, is then emptied and still there.
    Here the source leaves its place in one step, and only once the copy is verified. With
    ``keep`` a source that had to be copied stays, for the caller to delete (``True``)."""
    if dest.exists() or dest.is_symlink():
        raise ValueError("destination_occupied")
    try:
        os.rename(source, dest)
        return False
    except OSError:
        logger.info("a skill folder could not be renamed; copying it instead", exc_info=True)
    try:
        _copy_tree(source, dest)
    except (OSError, shutil.Error) as exc:
        raise _NotMoved() from exc
    if keep:
        return True
    if not _discard(source):
        _discard(dest)
        raise _NotMoved()
    return False


def _empty() -> dict:
    return {"version": 1, "paused": False, "last_run": None, "last_report": None,
            "run_count": 0,
            "archives": {}, "backups": {}, "ledger": [], "adopted": {}, "requests": {},
            "clocks": {},  # name -> when it last came back: its idle clock restarts there
            "leftovers": [],  # archive folders whose skill is back, or purged, still to be deleted
            "unfinished": None}  # what the restore of a backup moves, until it is done (``_take_up``)


class CuratorOperations:
    """Owner-facing read/preview/request/apply service for the curator verbs."""

    def __init__(self, loader, usage, curator, approvals, *, state_dir, archive_dir, get_setting,
                 holders=None, audit=None, batches=None):
        self.loader = loader
        self.usage = usage
        self.curator = curator
        self.approvals = approvals
        self.state_dir = Path(state_dir)
        self.archive_dir = Path(archive_dir)
        self.state_file = self.state_dir / "curator_operations.json"
        self.backup_dir = self.state_dir / "backups"
        self.get_setting = get_setting
        self.holders = holders
        self.audit = audit          # () -> the hub's intent log (H347): every applied change is recorded
        self.batches = batches      # () -> applied skill batches: which skill took another's place
        self.report_dir = self.state_dir / "reports"
        self._last_skipped: dict | None = None
        self._failed_on: str | None = None   # a nightly pass that failed is not retried the same day
        self._memo: dict | None = None       # what one read of the history has measured so far
        self._settled = False                # what a process that died half way left was looked at
        self._lock = threading.RLock()
        self._seen_state = self.state_file.exists() or self.state_file.is_symlink()
        usage_path = getattr(usage, "path", None)
        self._seen_usage = bool(usage_path and (Path(usage_path).exists() or Path(usage_path).is_symlink()))

    def _state(self) -> dict:
        if not self.state_file.exists():
            if self._seen_state or self.state_file.is_symlink():
                raise ValueError("state_unreadable")
            return _empty()
        self._seen_state = True
        if self.state_file.is_symlink() or not self.state_file.is_file():
            raise ValueError("state_unreadable")
        with self.state_file.open("rb") as handle:
            raw = handle.read(_MAX_JSON + 1)
        if len(raw) > _MAX_JSON:
            raise ValueError("state_unreadable")
        try:
            state = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("state_unreadable") from exc
        expected = _empty()
        if isinstance(state, dict):
            state.setdefault("clocks", {})  # state written before a returned skill had a clock
            state.setdefault("leftovers", [])
            state.setdefault("unfinished", None)
        if not isinstance(state, dict) or state.get("version") != 1 or any(
            not isinstance(state.get(k), type(v)) for k, v in expected.items() if v is not None
        ):
            raise ValueError("state_unreadable")
        state.setdefault("last_report", None)  # state written before this read projection existed
        for key, row in list(state["archives"].items()):
            # The process died between moving a skill and saying so: it is in its place, whole,
            # and the archive has nothing of it.
            if (not (self.archive_dir / row["folder"]).exists()
                    and _holds(Path(row["source_parent"]) / row["name"], row.get("tree_revision"))):
                state["archives"].pop(key)
        if not self._settled:
            self._settle(state)
        return state

    # ── after a process that died half way ───────────────────────────────────

    def _settle(self, state: dict) -> None:
        """Once in a process, before anything is judged: finish what is done but not recorded,
        and put back what was cut off. What cannot be done now is tried again at the next look."""
        changed = False
        for entry in state["ledger"]:
            if entry.get("status") not in {"in_progress", "partial_recovery"}:
                continue
            if entry.get("restores") and entry["status"] == "in_progress" and entry["id"] != (
                    state["unfinished"] or {}).get("ledger_id"):
                entry["status"], entry["reason"] = "refused", "hub_stopped"     # before its first move
                changed = True
            for key in entry.get("pending_archive_ids", []):
                row = state["archives"].get(key)
                folder = self.archive_dir / key
                if row and _holds(folder, row.get("tree_revision")) and row.get("identity") != _identity(folder):
                    row["identity"] = _identity(folder)     # it was copied, and the process died before it said so
                    changed = True
        shelved = {row["name"] for row in state["archives"].values()}
        with contextlib.suppress(OSError, ValueError):
            for name in list(self.loader.skills):
                if (name not in shelved and self._installed(name)
                        and (self._usage(name) or {}).get("state") == STATE_ARCHIVED):
                    self.usage.reconcile_controls(name, state=STATE_ACTIVE)     # it came back, and nobody noted it
                    state["clocks"][name] = _now()
                    changed = True
        if state["unfinished"]:
            try:
                self._take_up(state)
                changed = True
            except Exception:
                logger.warning("the restore of a skill backup that was cut off could not be put right yet", exc_info=True)
                return
        try:
            if changed:
                self._save(state)
            self._settled = True
        except (OSError, ValueError):
            logger.warning("the curator's journal could not be saved after a restart", exc_info=True)

    def _take_up(self, state: dict) -> None:
        """The restore of a backup the process died in. All its moves were made: say so.
        Otherwise the library goes back to what it was: each skill taken out returns to its place, or
        to the archive when the place is taken, and each copy brought in is dropped."""
        note = state["unfinished"]
        entry = next((row for row in state["ledger"] if row["id"] == note["ledger_id"]), None) or {}
        if "done" in note:
            entry.update(status="applied", after=note["done"].get("after", []),
                         receipt={key: value for key, value in note["done"].items() if key != "after"})
            if entry.get("card_id") in state["requests"]:
                state["requests"][entry["card_id"]]["status"] = "applied"
            if note["done"].get("passes"):
                self._mark_passes(note["done"]["passes"], note["ledger_id"])
            state["unfinished"] = None
            return
        stage = self.state_dir / note["stage"]
        for item in note["in"]:
            place = Path(item["place"])
            if _holds(place, item["tree_revision"]):
                if not _discard(place):
                    raise _NotMoved()
                self.loader.skills.pop(place.name, None)
        for item in note["out"]:
            hold, place, state_then = stage / item["hold"], Path(item["place"]), (item["usage"] or {}).get("state")
            if hold.is_dir() and not _holds(place, item["tree_revision"]):
                try:
                    _move_tree(hold, place)
                except ValueError:                  # something else has its place now
                    self._shelve(item["name"], None, item["fingerprint"], hold, state,
                                 "its place was taken while a backup was restored", parent=place.parent,
                                 approved=item["approved"])
                    continue
            self.usage.reconcile_controls(item["name"], state=state_then or STATE_ACTIVE,
                                          pinned=bool((item["usage"] or {}).get("pinned")))
        for name, row in note["usage"].items():
            if row is None:
                self.usage.restore_record(name, None)
            else:
                self.usage.reconcile_controls(name, state=row.get("state", STATE_ACTIVE), pinned=bool(row.get("pinned")))
        for folder in note["archives"]:             # copies from the backup that no row names yet
            if (self.archive_dir / folder).is_dir() and folder not in state["archives"] and not _discard(
                    self.archive_dir / folder) and folder not in state["leftovers"]:
                state["leftovers"].append(folder)
        if entry:
            entry["status"], entry["reason"] = "refused", "hub_stopped"
            self._audit(entry, "the hub stopped half way; the library was put back as it was")
        state["unfinished"] = None
        self._rediscover()

    def _sweep(self, state: dict) -> None:
        """Delete what an earlier act could not: only copies whose skill is whole elsewhere."""
        if self.archive_dir.is_symlink():
            return
        state["leftovers"] = [
            key for key in state["leftovers"]
            if key not in state["archives"] and (self.archive_dir / key).is_dir()
            and not _discard(self.archive_dir / key)]
        places = {self.archive_dir, *(Path(skill.path).parent for skill in self.loader.skills.values()),
                  *(Path(row["source_parent"]) for row in state["archives"].values())}
        for place in places:
            for aside in place.glob(f"{_MOVING}*"):
                if not aside.is_symlink():
                    shutil.rmtree(aside, ignore_errors=True)
        if not self.state_dir.is_symlink():
            kept = (state["unfinished"] or {}).get("stage")
            for name in ("curator-verify-*", "curator-rollback-*"):      # unpacked for one act only
                for stage in self.state_dir.glob(name):
                    if not stage.is_symlink() and stage.name != kept:
                        shutil.rmtree(stage, ignore_errors=True)

    def _save(self, state: dict) -> None:
        if self.state_dir.is_symlink() or self.backup_dir.is_symlink() or self.archive_dir.is_symlink():
            raise ValueError("state_unreadable")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > _MAX_JSON:
            raise ValueError("state_full")
        self._write_private(self.state_file, raw)
        self._seen_state = True

    @staticmethod
    def _write_private(target: Path, raw: bytes) -> None:
        fd, path = tempfile.mkstemp(prefix=".curator-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(path, 0o600)
            os.replace(path, target)
        finally:
            Path(path).unlink(missing_ok=True)

    @contextlib.contextmanager
    def _measured_once(self):
        """Judge many journal entries against one look at the library, under the lock."""
        self._memo = {}
        try:
            yield
        finally:
            self._memo = None

    def _once(self, key: tuple, measure):
        if self._memo is None:
            return measure()
        if key not in self._memo:
            self._memo[key] = measure()
        return self._memo[key]

    def _revision(self, path: Path) -> str:
        return self._once(("revision", str(path)), lambda: _tree_revision(path))

    def _usage(self, name: str) -> dict | None:
        return self._once(("usage", name), lambda: self._read_usage(name))

    def _read_usage(self, name: str) -> dict | None:
        # JsonStore can recover an invalid file as empty. Mutations must not do so.
        path = getattr(self.usage, "path", None)
        if path is not None and not Path(path).exists() and (self._seen_usage or Path(path).is_symlink()):
            raise ValueError("usage_unreadable")
        if path is not None and Path(path).exists():
            self._seen_usage = True
            if Path(path).is_symlink():
                raise ValueError("usage_unreadable")
            with Path(path).open("rb") as handle:
                raw = handle.read(_MAX_JSON + 1)
            if len(raw) > _MAX_JSON:
                raise ValueError("usage_unreadable")
            try:
                value = json.loads(raw)
            except (ValueError, UnicodeError) as exc:
                raise ValueError("usage_unreadable") from exc
            if not isinstance(value, dict) or not isinstance(value.get("skills"), dict):
                raise ValueError("usage_unreadable")
        return self.usage.get(name)

    def _usage_slice(self, name: str) -> dict:
        rec = self._usage(name)
        return {"exists": rec is not None, "pinned": bool((rec or {}).get("pinned")),
                "state": str((rec or {}).get("state") or STATE_ACTIVE)}

    def _skill(self, name: str) -> tuple[Any, str, Path]:
        return self._once(("skill", name), lambda: self._read_skill(name))

    def _read_skill(self, name: str) -> tuple[Any, str, Path]:
        if not isinstance(name, str) or not name or len(name) > 128:
            raise ValueError("invalid_name")
        skill = getattr(self.loader, "skills", {}).get(name)
        if skill is None or getattr(skill, "name", name) != name:
            raise ValueError("skill_missing")
        path = Path(skill.path)
        if not path.is_dir() or path.is_symlink() or path.name != name:
            raise ValueError("source_unavailable")
        self._source_parent_allowed(path.parent)
        standing = self.loader.owner_standing(skill)
        if standing.get("unreadable") or standing.get("bundled"):
            raise ValueError("source_protected")
        for marker in ("EXTERNAL_SOURCE", "PENDING_REVIEW", "ACQUIRED_SANDBOX_ONLY"):
            if (path / marker).exists() or (path / marker).is_symlink():
                raise ValueError("source_protected")
        rec = self._usage(name)
        if rec and rec.get("origin") == ORIGIN_IMPORT:
            raise ValueError("source_protected")
        snap = standing.get("snapshot") or source_snapshot(path)
        if not snap or snap.read_bytes("SKILL.md") is None:
            raise ValueError("source_unavailable")
        return skill, snap.fingerprint, path

    def _source_parent_allowed(self, parent: Path) -> None:
        if type(self.loader).__module__ == "agents.core.skills.loader":
            from .loader import _writable_skills_dir

            if parent.is_symlink() or parent.resolve() != _writable_skills_dir().resolve():
                raise ValueError("source_protected")

    def _quarantined(self, name: str) -> bool:
        """True while a skill awaits owner review or is sandbox-only (marker files)."""
        skill = getattr(self.loader, "skills", {}).get(name)
        if skill is None:
            return False
        path = Path(skill.path)
        return any((path / marker).exists() or (path / marker).is_symlink()
                   for marker in ("PENDING_REVIEW", "ACQUIRED_SANDBOX_ONLY"))

    def _managed(self, name: str, state: dict) -> bool:
        rec = self._usage(name)
        if rec and rec.get("origin") == ORIGIN_AGENT:
            return True
        adopted = state["adopted"].get(name)
        if adopted:
            try:
                return adopted == self._skill(name)[1]
            except (OSError, ValueError):
                return False
        return False

    def _references_clear(self, name: str, skill) -> None:
        if not callable(self.holders):
            raise ValueError("references_unavailable")
        try:
            holders = self.holders()
            if holders is None:
                raise ValueError("references_unavailable")
            # First: a switch is also a holder of the name, and says something else.
            if switches.off_reason(skill, current=switches.strict_state()) == "everywhere":
                raise ValueError("source_switched_off")
            if references.outside(name, skill, None, holders):
                raise ValueError("source_referenced")
            names = references.identities(skill)
            for other_name, other in self.loader.skills.items():
                if other_name == name:
                    continue
                read = references.read_skill(other_name, Path(other.path))
                if read.mentions(names):
                    raise ValueError("source_referenced")
                if read.unread:
                    raise ValueError("references_unavailable")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("references_unavailable") from exc

    def _age(self, rec: dict | None, returned: str | None = None) -> int | None:
        """Days since the skill was last active; coming back (``returned``) counts as activity."""
        rec = rec or {}
        anchor = latest_activity_at({**rec, "restored_at": max(
            (when for when in (rec.get("restored_at"), returned) if isinstance(when, str)), default=None)})
        if anchor is None:
            try:
                anchor = datetime.fromisoformat(str(rec.get("created_at")))
                if anchor.tzinfo is None:
                    anchor = anchor.replace(tzinfo=UTC)
            except (TypeError, ValueError):
                return None
        return (datetime.now(UTC) - anchor).days

    def _limit(self, filters: dict | None) -> int:
        try:
            return max(1, min(200, int((filters or {}).get("limit", 50))))
        except (TypeError, ValueError):
            return 50

    def read(self, view: str, filters: dict | None = None) -> dict:
        with self._lock:
            try:
                state = self._state()
                limit = self._limit(filters)
                if view == "status":
                    enabled = bool(self.get_setting("cognition.review_enabled", False))
                    records = [self._usage(name) or {} for name in self.loader.skills]
                    by_state: dict[str, int] = {}
                    for rec in records:
                        key = str(rec.get("state") or STATE_ACTIVE)
                        by_state[key] = by_state.get(key, 0) + 1
                    recent = sorted(((latest_activity_at(rec).isoformat(), name)
                                     for name, rec in zip(self.loader.skills, records, strict=True)
                                     if latest_activity_at(rec)), reverse=True)[:5]
                    runs = [row for row in reversed(state["ledger"]) if row.get("operation") == "run"]
                    master = bool(self.get_setting("cognition.enabled", False))
                    report = state.get("last_report")
                    cut = self._cut_short(state)
                    return {"ok": True, "enabled": enabled, "paused": state["paused"],
                            # A pass that never finished, and is not undone yet: its report may
                            # be missing; undoing it gives back everything it moved.
                            "cut_short": {key: cut[-1][key] for key in ("id", "at", "operation")} if cut else None,
                            # The night pass needs both switches of the learning loop; a pass
                            # the owner asks for needs neither.
                            "scheduled": enabled and master and not state["paused"],
                            "last_skipped": self._last_skipped,
                            "last_report_id": report.get("id") if isinstance(report, dict) else None,
                            "run_count": state["run_count"], "last_run": state["last_run"],
                            "last_summary": (runs[0].get("receipt") if runs else None),
                            "interval_days": 1, "pinned_count": sum(bool(rec.get("pinned")) for rec in records),
                            "by_state": by_state, "activity_leaders": [name for _at, name in recent],
                            "stale_days": self.get_setting("learning.curator_stale_days", 30),
                            "archive_days": self.get_setting("learning.curator_archive_days", 90),
                            "managed": sum(self._managed(n, state) for n in self.loader.skills),
                            "unmanaged": len(self._unmanaged(state)),
                            "archives": len(state["archives"]), "backups": len(state["backups"])}
                if view == "usage":
                    items = []
                    for name in sorted(self.loader.skills):
                        rec = self._usage(name) or {}
                        try:
                            skill = self.loader.skills[name]
                            standing = self.loader.owner_standing(skill)
                            snap = standing.get("snapshot") or source_snapshot(Path(skill.path))
                            digest = snap.fingerprint
                            if standing.get("bundled"):
                                origin = "bundled"
                            elif rec.get("origin") == ORIGIN_AGENT:
                                origin = ORIGIN_AGENT
                            elif rec.get("origin") == ORIGIN_IMPORT or (Path(skill.path) / "EXTERNAL_SOURCE").exists():
                                origin = ORIGIN_IMPORT
                            else:
                                origin = "unknown"
                        except (OSError, ValueError, KeyError, TypeError):
                            digest = None
                            origin = "unknown"
                        items.append({"name": name, "origin": origin, "fingerprint": digest,
                                      "managed": self._managed(name, state),
                                      "use_count": int(rec.get("use_count") or 0),
                                      "view_count": int(rec.get("view_count") or 0),
                                      "patch_count": int(rec.get("patch_count") or 0),
                                      "last_activity_at": (latest_activity_at(rec).isoformat()
                                                           if latest_activity_at(rec) else None),
                                      "pinned": bool(rec.get("pinned")),
                                      "state": rec.get("state", STATE_ACTIVE)})
                    for archive_id, archived in state["archives"].items():
                        rec = self._usage(archived["name"]) or {}
                        items.append({"name": archived["name"], "archive_id": archive_id,
                                      "damaged": self._damaged(archived),
                                      "origin": archived.get("origin", "unknown"),
                                      "fingerprint": archived["fingerprint"],
                                      "use_count": int(rec.get("use_count") or 0),
                                      "view_count": int(rec.get("view_count") or 0),
                                      "patch_count": int(rec.get("patch_count") or 0),
                                      "last_activity_at": (latest_activity_at(rec).isoformat()
                                                           if latest_activity_at(rec) else None),
                                      "pinned": bool(rec.get("pinned")), "state": STATE_ARCHIVED})
                    origin_filter = (filters or {}).get("origin")
                    if origin_filter:
                        items = [item for item in items if item["origin"] == origin_filter]
                    sort = (filters or {}).get("sort", "name")
                    if sort == "activity":
                        items.sort(key=lambda item: (item["use_count"] + item["view_count"], item["name"]), reverse=True)
                    elif sort == "recent":
                        items.sort(key=lambda item: item["last_activity_at"] or "", reverse=True)
                    return {"ok": True, "items": items[:limit], "total": len(items)}
                if view == "list-unmanaged":
                    items = self._unmanaged(state)
                    return {"ok": True, "items": items[:limit], "total": len(items)}
                if view == "list-archived":
                    items = []
                    for key, value in state["archives"].items():
                        items.append({"id": key, "name": value["name"], "at": value["at"],
                                      "fingerprint": value["fingerprint"], "damaged": self._damaged(value),
                                      "reason": value.get("reason", "")})
                    items.sort(key=lambda item: item["at"], reverse=True)
                    return {"ok": True, "items": items[:limit], "total": len(items)}
                if view == "ledger":
                    items = list(reversed(state["ledger"]))
                    name = (filters or {}).get("name")
                    if name:
                        items = [item for item in items if name in item.get("targets", [])]
                    undone = self._undone(state) | {(row.get("target_ids") or [None])[0] for row in state["ledger"]
                                                    if row.get("operation") == "rollback" and row.get("status") == "applied"}
                    with self._measured_once():
                        shown = [{**item, "undoable": item.get("id") not in undone and self._undoable(item, state)}
                                 for item in items[:limit]]
                    return {"ok": True, "items": shown, "total": len(items)}
                if view == "backups":
                    items = [{"id": key, "at": val["at"], "reason": val.get("reason", ""),
                              "skills": len(val.get("skills", {})), "pass": bool(val.get("before_pass")),
                              "ledger_id": val.get("created_by_ledger_id")}
                             for key, val in state["backups"].items()]
                    items.sort(key=lambda item: item["at"], reverse=True)
                    return {"ok": True, "items": items[:limit], "total": len(items)}
                if view == "reports":
                    journal = {row["id"]: row for row in state["ledger"]}
                    undone = self._undone(state)
                    reports = self._reports()
                    with self._measured_once():
                        items = [{"undoable": row["id"] in journal and row["id"] not in undone
                                  and self._undoable(journal[row["id"]], state)}
                                 | {key: row.get(key) for key in ("id", "at", "operation", "actor", "status",
                                                                "snapshot_id", "rolled_back")}
                                 | {key: len(row.get(key) or []) for key in ("retired", "stale", "kept", "renames")}
                                 for row in reports[:limit]]
                    return {"ok": True, "items": items, "total": len(reports)}
                if view == "report":
                    report = self._report(str((filters or {}).get("id") or ""))
                    if report is None:
                        return {"ok": False, "status": "refused", "reason": "report_missing"}
                    return {"ok": True, "report": report, "markdown": report_markdown(report)}
                return {"ok": False, "status": "refused", "reason": "unknown_view"}
            except (OSError, ValueError, KeyError, TypeError):
                return {"ok": False, "status": "refused", "reason": "state_unavailable"}

    @staticmethod
    def _left_damaged(archive_id: str, row: dict, so: str) -> dict:
        return {"name": row["name"], "id": archive_id, "code": "archive_damaged",
                "reason": f"its archive is damaged (a file in it changed, or its folder is missing), {so}"}

    def _damaged(self, row: dict) -> bool:
        """An archive whose folder is missing or no longer holds the bytes that were put there."""
        return not _holds(self.archive_dir / row["folder"], row.get("tree_revision"))

    def legacy_status(self) -> dict:
        """Existing cognition API shape, derived only from committed governed runs."""
        with self._lock:
            try:
                state = self._state()
                last_run = state.get("last_run")
                report = state.get("last_report")
                if not isinstance(report, dict) or not last_run or report.get("date") != str(last_run)[:10]:
                    report = None
                else:
                    lifecycle = report.get("lifecycle") or {}
                    report = {"date": report["date"],
                              "lifecycle": {"considered": int(lifecycle.get("considered", 0)),
                                            "stale": list(lifecycle.get("stale", [])),
                                            "archived": list(lifecycle.get("archived", []))},
                              "proposals": report.get("proposals")}
                return {"available": True, "last_run": str(last_run)[:10] if last_run else None,
                        "last_result": report}
            except (OSError, ValueError, KeyError, TypeError):
                return {"available": False, "last_run": None, "last_result": None}

    def _unmanaged(self, state: dict) -> list[dict]:
        items = []
        for name in sorted(self.loader.skills):
            try:
                _skill, digest, _path = self._skill(name)
                if not self._managed(name, state):
                    items.append({"name": name, "fingerprint": digest,
                                  "reason": "origin_unknown", "age_days": self._age(self._usage(name))})
            except ValueError:
                continue
        return items

    def _days(self, operation: str, args: dict) -> int:
        default = self.get_setting("learning.curator_archive_days", 90) if operation == "prune" else self.get_setting("learning.curator_purge_days", 0)
        days = args.get("days", default)
        if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 36500:
            raise ValueError("invalid_days" if operation == "prune" else "purge_disabled")
        return days

    def _backup_source_ok(self, path: Path) -> None:
        if path.is_symlink() or not path.is_dir():
            raise ValueError("backup_source_unavailable")
        for item in path.rglob("*"):
            if item.is_symlink():
                raise ValueError("backup_source_unavailable")
            if item.is_file() and any(part in _FILE_EXCLUDES for part in item.relative_to(path).parts):
                raise ValueError("backup_excluded_artifacts")

    @staticmethod
    def _outside(saved: dict) -> tuple[set, set]:
        """What was there when a pass took its snapshot and is not in it: skills the pass
        could not have touched (awaiting review, unreadable) and every older archive. A
        rollback to that snapshot leaves them as they are."""
        outside = saved.get("outside") or {}
        return set(outside.get("skills") or {}), set(outside.get("archives") or [])

    def _snapshot_scope_ok(self, saved: dict, state: dict) -> None:
        if saved.get("scope") != "managed_slice":
            return
        active = saved.get("skills", {})
        archived = saved.get("archives", {})
        beside, beside_archives = self._outside(saved)
        current_active: dict[str, dict] = {}
        archived_names = {row["name"] for row in archived.values()}
        for name in self.loader.skills:
            if name in beside or (name not in active and name not in archived_names
                                  and not self._managed(name, state)):
                continue
            _skill, fingerprint, path = self._skill(name)
            current_active[name] = {"fingerprint": fingerprint, "tree_revision": self._revision(path),
                                    "parent": str(path.parent), "identity": _identity(path)}
        current_archived = {key: row for key, row in state["archives"].items() if key not in beside_archives}
        origin_id = saved.get("created_by_ledger_id")
        origin_index = next((i for i, row in enumerate(state["ledger"]) if row.get("id") == origin_id), None)
        if origin_index is None:
            raise ValueError("snapshot_scope_changed")
        # A safety backup is captured inside its rollback entry before the move;
        # that same entry can prove the subsequent transition.
        later = [row for row in state["ledger"][origin_index:] if row.get("status") == "applied"]
        claims: set[tuple[str, str]] = set()

        def claim(side: str, key: str) -> None:
            token = (side, key)
            if token in claims:
                raise ValueError("snapshot_scope_changed")
            claims.add(token)

        def archive_lineage(archive_id: str) -> bool:
            return any(archive_id in row.get("receipt", {}).get("archive_ids", [])
                       for row in later if row.get("operation") in {"archive", "prune", "run", "rollback"})

        def restore_lineage(archive_id: str, name: str, identity: list[int]) -> bool:
            for row in later:
                if ((row.get("operation") == "restore" and archive_id in row.get("target_ids", []) or
                     row.get("operation") == "rollback" and archive_id in row.get("receipt", {}).get("removed_archives", []))
                    and row.get("receipt", {}).get("restored_identity", {}).get(name) == identity):
                    return True
            return False

        for name, selected in active.items():
            before = selected.get("usage")
            now = self._usage(name)
            if before and now and before.get("origin") != now.get("origin"):
                raise ValueError("snapshot_origin_changed")
            current = current_active.get(name)
            if current is not None:
                if any(current.get(key) != selected.get(key)
                       for key in ("fingerprint", "tree_revision")):
                    raise ValueError("rollback_conflict")
                # Coming back can make a new folder (a copy, or the snapshot's): the journal says so.
                if current["parent"] != selected.get("parent") or (
                        current["identity"] != selected.get("identity") and not any(
                            row.get("receipt", {}).get("restored_identity", {}).get(name) == current["identity"]
                            for row in later)):
                    raise ValueError("snapshot_scope_changed")
                claim("active", name)
                continue
            candidates = [(archive_id, row) for archive_id, row in current_archived.items()
                          if row.get("name") == name and row.get("fingerprint") == selected.get("fingerprint")
                          and row.get("tree_revision") == selected.get("tree_revision")
                          and row.get("source_parent") == selected.get("parent")
                          and _identity(self.archive_dir / row["folder"]) == row.get("identity")
                          and archive_lineage(archive_id)]
            if len(candidates) != 1:
                raise ValueError("snapshot_scope_changed")
            claim("archive", candidates[0][0])

        for archive_id, selected in archived.items():
            current = current_archived.get(archive_id)
            if current is not None:
                if current != selected or _identity(self.archive_dir / current["folder"]) != selected.get("identity"):
                    raise ValueError("snapshot_scope_changed")
                claim("archive", archive_id)
                continue
            name = selected["name"]
            active_now = current_active.get(name)
            if (active_now is None or active_now["fingerprint"] != selected["fingerprint"] or
                active_now["tree_revision"] != selected["tree_revision"] or
                active_now["parent"] != selected["source_parent"] or
                not restore_lineage(archive_id, name, active_now["identity"])):
                raise ValueError("snapshot_scope_changed")
            claim("active", name)

        actual = {("active", name) for name in current_active}
        actual.update(("archive", archive_id) for archive_id in current_archived)
        if claims != actual:
            raise ValueError("snapshot_scope_changed")

    def _control_superseded(self, state: dict, original: dict) -> bool:
        operation = original.get("operation")
        if operation not in {"pin", "unpin", "pause", "resume"}:
            return False
        name = (original.get("targets") or [None])[0]
        found = False
        for row in state["ledger"]:
            if row.get("id") == original.get("id"):
                found = True
                continue
            if not found or row.get("status") != "applied":
                continue
            later = row.get("operation")
            if operation in {"pin", "unpin"}:
                if later in {"pin", "unpin"} and name in row.get("targets", []):
                    return True
                undo = row.get("receipt", {}).get("undo", {})
                if later == "rollback" and (undo.get("kind") == "usage" and undo.get("name") == name or
                                             row.get("receipt", {}).get("backup_id")):
                    return True
            elif (later in {"pause", "resume"} or
                  later == "rollback" and (
                      row.get("receipt", {}).get("backup_id") or
                      row.get("receipt", {}).get("undo", {}).get("kind") == "pause"
                  )):
                return True
        return False

    def _plan(self, operation: str, args: dict, state: dict) -> dict:
        if operation not in MUTATIONS or not isinstance(args, dict):
            raise ValueError("invalid_operation")
        if operation == "run" and not isinstance(args.get("consolidate", False), bool):
            raise ValueError("invalid_consolidate")
        targets, kept, considered = [], [], 0
        if operation == "adopt" and args.get("all_unmanaged"):
            targets = [{"name": x["name"], "fingerprint": x["fingerprint"]} for x in self._unmanaged(state)]
        elif operation in _TARGET_OPS:
            name = args.get("name")
            _skill, digest, _path = self._skill(name)
            rec = self._usage(name) or {}
            if operation == "adopt":
                if self._managed(name, state):
                    raise ValueError("already_managed")
            elif operation == "archive" and not self._managed(name, state):
                raise ValueError("unmanaged")
            if operation == "archive" and rec.get("pinned"):
                raise ValueError("pinned")
            if operation == "archive":
                self._references_clear(name, _skill)
            if operation == "pin" and rec.get("pinned") or operation == "unpin" and not rec.get("pinned"):
                raise ValueError("already_set")
            targets = [{"name": name, "fingerprint": digest, "path": str(_path),
                        "tree_revision": _tree_revision(_path), "usage": _fingerprint(rec)}]
        elif operation in {"run", "prune"}:
            targets, kept, considered = self._retirements(operation, args, state)
        elif operation in {"restore", "purge"}:
            if operation == "restore":
                ids = [args.get("archive_id")]
            else:
                days = self._days("purge", args)
                ids = args.get("archive_ids") or list(state["archives"])
            for archive_id in ids:
                record = state["archives"].get(archive_id)
                if not record:
                    raise ValueError("archive_missing")
                path = self.archive_dir / record["folder"]
                if operation == "purge" and self._damaged(record):
                    if not args.get("archive_ids"):
                        kept.append(self._left_damaged(archive_id, record, "so it is deleted only when you name it"))
                    elif target := self._damaged_target(archive_id, record, days):
                        targets.append(target)
                    continue
                if path.parent != self.archive_dir or path.is_symlink() or not path.is_dir():
                    raise ValueError("archive_unavailable")
                snap = source_snapshot(path)
                if snap.fingerprint != record["fingerprint"] or _tree_revision(path) != record.get("tree_revision"):
                    raise ValueError("archive_drifted")
                if _identity(path) != record.get("identity"):
                    raise ValueError("archive_drifted")
                if operation == "purge":
                    if (self._usage(record["name"]) or {}).get("pinned"):
                        raise ValueError("pinned")
                    self._references_clear(record["name"], type("ArchivedSkill", (), {"name": record["name"], "path": path})())
                    at = datetime.fromisoformat(record["at"])
                    age = (datetime.now(UTC) - max(at, datetime.fromtimestamp(path.stat().st_mtime, UTC))).days
                    if age < days:
                        continue
                targets.append({"id": archive_id, "name": record["name"], "fingerprint": snap.fingerprint,
                                "tree_revision": record["tree_revision"], "folder": record["folder"]})
            if operation == "restore" and self._installed(record["name"]):
                raise ValueError("destination_occupied")
            if operation == "restore":
                destination = Path(record["source_parent"]) / record["name"]
                self._source_parent_allowed(destination.parent)
                self._place_free(destination, _files_of(path) if destination.exists() else {})
                switches.strict_state()
        elif operation == "rollback":
            ledger_id, backup_id = args.get("ledger_id"), args.get("backup_id")
            if not ledger_id and not backup_id and state["backups"]:
                backup_id = max(state["backups"], key=lambda key: state["backups"][key]["at"])
            if bool(ledger_id) == bool(backup_id):
                raise ValueError("rollback_target_required")
            collection = state["ledger"] if ledger_id else state["backups"]
            record = next((row for row in collection if row.get("id") == ledger_id), None) if ledger_id else collection.get(backup_id)
            if not record:
                raise ValueError("rollback_target_missing")
            changes = (self._undo_plan(record, state, left=kept) if ledger_id
                       else self._backup_plan(backup_id, record, state))
            targets = [{"id": ledger_id or backup_id, "fingerprint": _fingerprint(record), "changes": changes}]
        elif operation in {"backup", "pause", "resume"}:
            if operation == "pause" and state["paused"] or operation == "resume" and not state["paused"]:
                raise ValueError("already_set")
            if operation == "backup":
                targets = [{"name": n, "fingerprint": self._skill(n)[1],
                            "tree_revision": _tree_revision(self._skill(n)[2]),
                            "identity": _identity(self._skill(n)[2])} for n in sorted(self.loader.skills)
                           if self._managed(n, state)]
                for target in targets:
                    self._backup_source_ok(self._skill(target["name"])[2])
                for archive_id, archived in state["archives"].items():
                    if self._damaged(archived):
                        kept.append(self._left_damaged(archive_id, archived, "so it is not in this backup"))
                        continue
                    self._backup_source_ok(self.archive_dir / archived["folder"])
                    targets.append({"name": archived["name"], "archive_id": archive_id,
                                    "fingerprint": archived["fingerprint"],
                                    "tree_revision": archived["tree_revision"],
                                    "identity": archived["identity"]})
        if operation not in {"pause", "resume", "backup", "run"} and not targets:
            raise ValueError("no_targets")
        plan = {"operation": operation, "args": args, "targets": targets, "kept": kept, "considered": considered,
                "state_revision": _fingerprint({k: state[k] for k in ("paused", "archives", "adopted", "backups")})}
        return plan

    def _damaged_target(self, archive_id: str, record: dict, days: int) -> dict | None:
        """What a purge deletes of a damaged archive the owner named: what is left of it (saved first,
        as it is now), or only its row when the folder is gone. None: it is not old enough."""
        path = self.archive_dir / record["folder"]
        if path.parent != self.archive_dir or path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("archive_unavailable")
        if (self._usage(record["name"]) or {}).get("pinned"):
            raise ValueError("pinned")
        if (datetime.now(UTC) - datetime.fromisoformat(record["at"])).days < days:
            return None
        there = path.is_dir()
        return {"id": archive_id, "name": record["name"], "folder": record["folder"], "damaged": True,
                "fingerprint": source_snapshot(path).fingerprint if there else None,
                "tree_revision": _tree_revision(path) if there else None}

    def _installed(self, name: str) -> bool:
        skill = self.loader.skills.get(name)
        return skill is not None and Path(skill.path).exists()

    @staticmethod
    def _place_free(place: Path, files: dict[str, str]) -> bool:
        """Whether a skill of these *files* can go to *place*; ``False``: once the remains there
        are cleared. A folder with a ``SKILL.md``, or with anything of its own, is not remains."""
        if not place.exists() and not place.is_symlink():
            return True
        if (place / "SKILL.md").exists() or (place / "SKILL.md").is_symlink():
            raise ValueError("destination_occupied")
        if not _only_remains(place, files):
            raise ValueError("folder_in_the_way")
        return False

    # ── what a rollback would do (H604) ──────────────────────────────────────

    def _undo_plan(self, record: dict, state: dict, *, verify: bool = True, left: list | None = None) -> list[dict]:
        """What undoing one journal entry changes, skill by skill. Every reason it cannot be
        done whole is raised here, before the owner is asked and again before the first move.
        ``verify=False`` leaves out what is slow: a snapshot's tar, and who still uses a skill.
        ``left`` gets the skills of the entry that stay as they are, each with why."""
        operation = record.get("operation")
        if operation in _PASSES and record["id"] in self._undone(state):
            raise ValueError("already_rolled_back")
        if record.get("status") != "applied" and not self._interrupted_pass(record, state):
            raise ValueError("rollback_target_unavailable")
        if self._control_superseded(state, record):
            raise ValueError("rollback_superseded")
        if operation not in _UNDOABLE:
            raise ValueError("rollback_unsupported")
        if operation in _RETIRES:
            returns, revived, stay = self._returning(record, state)
            if left is not None:
                left += stay
            if operation == "archive" and not returns:
                raise ValueError("nothing_to_undo")
            if verify and any(item["from_snapshot"] for item in returns):
                self._saved_files(record["snapshot_id"], state)
            return [*({"name": item["name"], "reason": "comes back from the snapshot" if item["from_snapshot"]
                       else "is already back in its place" if item["folder"] is None
                       else "comes back from the archive"} for item in returns),
                    *({"name": name, "reason": "is no longer marked stale"} for name in revived)]
        if operation == "restore":
            name = record["targets"][0]
            skill, digest, _path = self._skill(name)
            if digest != (record.get("after") or [None])[0]:
                raise ValueError("rollback_conflict")
            if self.usage.pin_blocks(name):
                raise ValueError("pinned")
            if verify:
                self._references_clear(name, skill)
            return [{"name": name, "reason": "goes back to the archive"}]
        if operation == "purge" or (operation == "rollback" and not record.get("receipt", {}).get("undo")):
            if operation == "rollback" and self._gave_back(record, state):
                raise ValueError("undo_is_final")
            recovery_id = record.get("receipt", {}).get("backup_id")
            if not recovery_id or recovery_id not in state["backups"]:
                raise ValueError("rollback_target_unavailable")
            return self._backup_plan(recovery_id, state["backups"][recovery_id], state, verify=verify)
        undo = record.get("receipt", {}).get("undo") or {}
        names = (list(undo.get("values", {})) or [undo.get("name")]) if operation == "rollback" else record["targets"]
        return [{"name": name or "the nightly pass", "reason": f"{operation} is undone"} for name in names or [None]]

    @staticmethod
    def _gave_back(record: dict, state: dict) -> bool:
        """Whether a rollback undid a retirement. Its safety copy holds only the archives, so
        replaying it would leave each skill both installed and archived."""
        target = (record.get("target_ids") or [None])[0]
        return any(row.get("id") == target and row.get("operation") in _RETIRES for row in state["ledger"])

    def _undoable(self, record: dict, state: dict) -> bool:
        """Whether the console offers to undo this entry: the preview would take it, or would
        name something the owner can clear first."""
        try:
            self._undo_plan(record, state, verify=False)
            return True
        except ValueError as exc:
            return str(exc) in _CLEARABLE
        except (OSError, KeyError, TypeError):
            return False

    def _saved_files(self, backup_id: str, state: dict) -> dict[str, str]:
        """The files of a snapshot or backup, verified: member path to sha256."""
        return self._verify_backup(self.backup_dir / f"{backup_id}.tar.gz", state["backups"][backup_id]["digest"])

    def _backup_plan(self, backup_id: str, record: dict, state: dict, *, verify: bool = True) -> list[dict]:
        """Refuse a backup that cannot be restored whole; otherwise what restoring it changes."""
        self._snapshot_scope_ok(record, state)
        files = self._saved_files(backup_id, state) if verify else {}
        whole = record.get("scope") == "managed_slice"
        changes = []
        for name, saved in record.get("skills", {}).items():
            self._source_parent_allowed(Path(saved["parent"]))
            if name in self.loader.skills:
                if (self._skill(name)[1] != saved["fingerprint"] or
                        self._revision(Path(self.loader.skills[name].path)) != saved.get("tree_revision")):
                    raise ValueError("rollback_conflict")
                if not whole:
                    raise ValueError("already_installed")
            else:
                self._place_free(Path(saved["parent"]) / name, self._members(files, "skills", name))
                changes.append({"name": name, "reason": "comes back"})
            now, then = self._usage(name) or {}, saved.get("usage") or {}
            if bool(now.get("pinned")) != bool(then.get("pinned")):
                changes.append({"name": name, "reason": "is pinned again" if then.get("pinned") else "loses its pin"})
            if name in self.loader.skills and now.get("state", STATE_ACTIVE) != then.get("state", STATE_ACTIVE):
                changes.append({"name": name, "reason": f"is marked {then.get('state', STATE_ACTIVE)} again"})
        for archive_id, saved in record.get("archives", {}).items():
            current_archive = state["archives"].get(archive_id)
            if current_archive:
                if current_archive != saved:
                    raise ValueError("rollback_conflict")
                continue
            destination = self.archive_dir / saved["folder"]
            if (destination.exists() or destination.is_symlink()) and not (
                    saved["folder"] in state["leftovers"] and _holds(destination, saved.get("tree_revision"))):
                raise ValueError("rollback_conflict")
            if not whole and self._installed_as(saved):
                # The skill left this archive by coming back: it is not archived a second time.
                raise ValueError("already_installed")
            changes.append({"name": saved["name"], "reason": "goes back to the archive"
                            if whole and saved["name"] in self.loader.skills else "its archive comes back"})
        for current_id, current_archive in state["archives"].items():
            if current_id in self._outside(record)[1]:
                continue
            path = self.archive_dir / current_archive["folder"]
            digest = self._once(("bytes", str(path)), lambda path=path: source_snapshot(path).fingerprint)
            if path.is_symlink() or digest != current_archive["fingerprint"]:
                raise ValueError("archive_drifted")
            if self._revision(path) != current_archive.get("tree_revision"):
                raise ValueError("archive_drifted")
        if whole:
            then = record["state_snapshot"]
            if then["paused"] != state["paused"]:
                changes.append({"name": "the nightly pass", "reason": "is paused again" if then["paused"] else "is no longer paused"})
            for name in sorted(set(then["adopted"]) ^ set(state["adopted"])):
                changes.append({"name": name, "reason": "is managed again" if name in then["adopted"] else "is no longer managed"})
        return changes

    @staticmethod
    def _members(files: dict[str, str], bucket: str, key: str) -> dict[str, str]:
        prefix = f"{bucket}/{key}/"
        return {name[len(prefix):]: digest for name, digest in files.items() if name.startswith(prefix)}

    def _installed_as(self, saved: dict) -> bool:
        skill = self.loader.skills.get(saved["name"])
        try:
            return skill is not None and _tree_revision(Path(skill.path)) == saved.get("tree_revision")
        except (OSError, ValueError):
            return False

    def _retirements(self, operation: str, args: dict, state: dict) -> tuple[list[dict], list[dict], int]:
        """What a pass would retire or mark stale, what it leaves alone, and why for each.

        One skill that cannot be judged (referenced elsewhere, awaiting review, changed
        since its adoption) is left alone with its reason; it does not stop the pass."""
        days = self._days("prune", args) if operation == "prune" else None
        archive_days = int(self.get_setting("learning.curator_archive_days", 90) or 90)
        stale_days = int(self.get_setting("learning.curator_stale_days", 30) or 30)
        targets: list[dict] = []
        kept: list[dict] = []
        considered = 0

        def keep(name: str, code: str, why: str) -> None:
            kept.append({"name": name, "code": code, "reason": why})

        for name in sorted(self.loader.skills):
            rec = self._usage(name) or {}
            adopted = name in state["adopted"]
            if rec.get("origin") != ORIGIN_AGENT and not adopted:
                continue  # the owner's own, imported and shipped skills are never aged out
            if self.usage.pin_blocks(name):
                keep(name, "pinned", "pinned by you")
                continue
            if operation == "run" and not adopted and not self.usage.curatable(name):
                keep(name, "not_curated", "made in a turn at your request; a pass never ages it out")
                continue
            if self._quarantined(name):
                keep(name, "awaiting_review", "awaiting your review")
                continue
            try:
                skill, digest, path = self._skill(name)
                self._backup_source_ok(path)
                revision = _tree_revision(path)
            except (OSError, ValueError) as exc:
                code = str(exc) if str(exc) == "backup_excluded_artifacts" else "source_unavailable"
                keep(name, code, "holds generated files a snapshot cannot carry" if code != "source_unavailable"
                     else "its files are protected or could not be read")
                continue
            if adopted and state["adopted"][name] != digest:
                keep(name, "changed_since_adoption", "changed since you adopted it; adopt it again to manage it")
                continue
            if rec.get("restore_pending") is True:
                keep(name, "restored", "you moved it back; its idle time starts again now")
                continue
            age = self._age(rec, state["clocks"].get(name))
            if age is None:
                keep(name, "no_activity_record", "no usable date to measure its idle time from")
                continue
            considered += 1
            used = any(rec.get(key) for key in ("last_used_at", "last_viewed_at", "last_patched_at"))
            idle = f"not used for {age} days" if used else f"never used in the {age} days it has been here"
            if operation == "prune":
                action, why = "archive", f"{idle}; you asked to retire skills idle {days} days or more"
                due = age >= days
            elif age > archive_days:
                action, why, due = "archive", f"{idle}; skills idle more than {archive_days} days are retired", True
            else:
                action, why = "stale", f"{idle}; marked stale after {stale_days} days"
                due = age > stale_days
            if not due:
                keep(name, "in_use", f"last active or made {age} day(s) ago")
                continue
            if action == "stale" and rec.get("state") == STATE_STALE:
                keep(name, "already_stale", f"already stale; retired after {archive_days} idle days")
                continue
            try:
                self._references_clear(name, skill)
            except ValueError as exc:
                code = str(exc)
                # A skill something still names may go stale, but it is never retired.
                if action == "archive" or code != "source_referenced":
                    keep(name, code, {"source_referenced": "another skill, bundle, job or setting still uses it",
                                      "source_switched_off": "you switched it off everywhere; that is not neglect",
                                      }.get(code, "what refers to it could not be read"))
                    continue
            targets.append({"name": name, "action": action, "reason": why, "age_days": age,
                            "fingerprint": digest, "path": str(path), "tree_revision": revision,
                            "usage": _fingerprint(rec)})
        return targets, kept, considered

    def preview(self, operation: str, args: dict | None = None) -> dict:
        return self._previewed(operation, args)[0]

    def _previewed(self, operation: str, args: dict | None) -> tuple[dict, dict, dict]:
        """:meth:`preview`, with the plan and the state it was made from."""
        with self._lock:
            try:
                state = self._state()
                plan = self._plan(operation, args or {}, state)
                shown = {"ok": True, "status": "preview", "operation": operation,
                         "targets": [{k: v for k, v in item.items() if k not in {"path", "folder"}} for item in plan["targets"]],
                         "preview_fingerprint": _plan_fingerprint(plan)}
                if operation in _PASSES:
                    # What happens first, what is left alone and why: a preview the owner can judge.
                    shown |= {"kept": plan["kept"], "considered": plan["considered"], "snapshot_first": True}
                elif plan["kept"]:
                    shown["kept"] = plan["kept"]
                return shown, plan, state
            except (OSError, ValueError, TypeError, KeyError) as exc:
                return {"ok": False, "status": "refused", "operation": operation,
                        "reason": _refusal(exc)}, {}, {}

    def _authorize(self, authorize, plan: dict, phase: str, *, card_id: str | None = None) -> str:
        if not callable(authorize):
            return "error"
        operation = plan["operation"]
        payload = {"kind": "skill.generation" if operation in {"run", "pause", "resume", "adopt", "backup"} else "skill.install",
                   "operation": operation, "phase": phase, "preview_fingerprint": _plan_fingerprint(plan),
                   "targets": [{"name": row.get("name"), "fingerprint": row.get("fingerprint")} for row in plan["targets"]],
                   "actor": "curator" if phase == "scheduled" else "owner", "origin": "generated" if phase == "scheduled" else "owner",
                   "risk_tier": 3 if operation == "purge" else 2}
        if card_id:
            payload["card_id"] = card_id
        try:
            result = authorize(payload)
        except Exception:
            return "error"
        return result if type(result) is str and result in {"grant", "queue", "deny"} else "error"

    @staticmethod
    def _card_summary(plan: dict) -> str:
        operation, targets = plan["operation"], plan["targets"]
        if operation == "rollback" and (targets[0].get("changes") or plan["kept"]):
            said = [f"{row['name']} {row['reason']}" for row in [*plan["kept"], *targets[0].get("changes", [])]]
            return f"Curator rollback: {'; '.join(said[:5])}{'; …' if len(said) > 5 else ''}"[:500]
        if operation not in _PASSES:
            return f"Curator {operation}"
        parts = []
        for action, verb in (("archive", "retire"), ("stale", "mark stale")):
            names = [row["name"] for row in targets if row["action"] == action]
            if names:
                parts.append(f"{verb} {len(names)} ({', '.join(names[:5])}{', …' if len(names) > 5 else ''})")
        return f"Curator {operation}: {'; '.join(parts) or 'nothing to retire'}; a snapshot is taken first"

    def request(self, operation: str, args: dict | None = None, *, preview_fingerprint: str,
                actor: str, authorize) -> dict:
        with self._lock:
            result, plan, state = self._previewed(operation, args)     # measured once, under this lock
            if not result["ok"] or result["preview_fingerprint"] != preview_fingerprint:
                return {"ok": False, "status": "refused", "reason": "stale_preview"}
            if actor != "owner":
                return {"ok": False, "status": "refused", "reason": "untrusted_actor"}
            try:
                verdict = self._authorize(authorize, plan, "request")
                if verdict not in {"grant", "queue"}:
                    return {"ok": False, "status": "refused", "reason": "authorization_denied"}
                card = self.approvals.request({"tool": f"skill.curator.{operation}", "agent": "curator",
                                               "risk_tier": 3 if operation == "purge" else 2,
                                               "summary": self._card_summary(plan),
                                               "args": {"operation": operation, "args": args or {},
                                                        "preview_fingerprint": preview_fingerprint,
                                                        "targets": plan["targets"]}})
                # What the pass leaves alone was shown; the card decides only the targets.
                state["requests"][card["id"]] = {
                    "plan": {k: v for k, v in plan.items() if k != "kept"}, "status": "pending"}
                self._save(state)
                return {"ok": True, "status": "pending", "card_id": card["id"],
                        "request_id": card["id"], "preview_fingerprint": preview_fingerprint,
                        "targets": result["targets"]}
            except (OSError, ValueError, KeyError, TypeError):
                return {"ok": False, "status": "refused", "reason": "state_unavailable"}

    def apply_decision(self, card_id: str, *, authorize) -> dict:
        with self._lock:
            try:
                state = self._state()
                request = state["requests"].get(card_id)
                card = self.approvals.get(card_id)
                if not request or request.get("status") != "pending" or not card or card.get("status") != "approved" or card.get("decided_by") != "user":
                    return {"ok": False, "status": "refused", "reason": "approval_missing"}
                plan = request["plan"]
                if card.get("tool") != f"skill.curator.{plan['operation']}" or card.get("args") != {
                    "operation": plan["operation"], "args": plan["args"],
                    "preview_fingerprint": _plan_fingerprint(plan), "targets": plan["targets"]}:
                    return {"ok": False, "status": "refused", "reason": "approval_mismatch"}
                current = self._plan(plan["operation"], plan["args"], state)
                if _plan_fingerprint(current) != _plan_fingerprint(plan):
                    return {"ok": False, "status": "refused", "reason": "stale_preview"}
                verdict = self._authorize(authorize, plan, "apply", card_id=card_id)
                if verdict not in {"grant", "queue"}:
                    return {"ok": False, "status": "refused", "reason": "authorization_denied"}
                applied = self._apply(current, state, card_id=card_id, actor="owner")
                if (applied.get("ok") and plan["operation"] == "run" and plan["args"].get("consolidate")):
                    applied["proposals"] = self.apply_proposals()
                    if not applied["proposals"].get("ok"):
                        applied["status"] = "partial_recovery"
                        applied["ok"] = False
                return applied
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return {"ok": False, "status": "refused", "reason": _refusal(exc)}

    def run_scheduled(self, *, authorize) -> dict:
        """The night pass. What it did is in its report; why it did not run is in ``status``."""
        with self._lock:
            out = self._run_scheduled_locked(authorize)
            if not out.get("ok") and out.get("reason") not in {"already_ran_today", "failed_today"}:
                self._last_skipped = {"at": _now(), "reason": str(out.get("reason") or "failed")}
            return out

    def _run_scheduled_locked(self, authorize) -> dict:
        today = datetime.now(UTC).date().isoformat()
        try:
            if not bool(self.get_setting("cognition.review_enabled", False)):
                return {"ok": False, "status": "skipped", "reason": "curator_disabled"}
            state = self._state()
            if state["paused"]:
                return {"ok": False, "status": "skipped", "reason": "paused"}
            if state["last_run"] and str(state["last_run"])[:10] == today:
                return {"ok": False, "status": "skipped", "reason": "already_ran_today"}
            if self._failed_on == today:
                return {"ok": False, "status": "skipped", "reason": "failed_today"}
            plan = self._plan("run", {}, state)
            if self._authorize(authorize, plan, "scheduled") != "grant":
                return {"ok": False, "status": "refused", "reason": "authorization_denied"}
            out = self._apply(plan, state, card_id=None, actor="curator")
            self._failed_on = None if out.get("ok") else today
            return out
        except (OSError, ValueError, KeyError, TypeError):
            return {"ok": False, "status": "refused", "reason": "state_unavailable"}

    def apply_proposals(self) -> dict:
        """Journal the existing exact-card proposal pass; pause does not gate it.

        The autonomy tick calls this every minute of the night, so an entry and a signed
        record are made only for a change the owner approved. A proposal still waiting for the
        owner makes none, and an approved one that keeps being refused (a halt, a file that
        cannot be written) keeps one entry until its outcome changes."""
        with self._lock:
            entry = None
            try:
                state = self._state()
                proposals = getattr(self.curator, "_proposals", None)
                sync = getattr(self.curator, "_sync_approval_decisions", None)
                if callable(sync):
                    sync()  # a card decided since: its proposal is approved now
                approved = proposals.list("approved") if proposals is not None else []
                waiting = proposals.list("pending") if proposals is not None else []
                before = {}
                for name in {row.get("skill") for row in approved + waiting if isinstance(row, dict)}:
                    skill = self.loader.skills.get(name)
                    if skill is not None:
                        before[name] = source_snapshot(Path(skill.path)).fingerprint
                ids = sorted(str(row.get("id")) for row in approved)
                said = None
                if approved:
                    entry, said = self._proposal_entry(state, ids, before)
                    self._save(state)
                result = self.curator.apply_decisions()
                if entry is None:
                    if not result.get("outcomes"):
                        if self._note_proposal_result(state, result):
                            self._save(state)
                        return {**result, "ok": True, "status": "no_changes"}
                    entry, _said = self._proposal_entry(state, ids, before)  # decided a moment ago
                after = {}
                for name in before:
                    skill = self.loader.skills.get(name)
                    if skill is not None:
                        after[name] = source_snapshot(Path(skill.path)).fingerprint
                entry["targets"] = sorted(name for name in set(before) | set(after)
                                          if before.get(name) != after.get(name))
                entry["after"] = after
                entry["outcomes"] = [{k: row.get(k) for k in ("skill", "proposal_id", "ok", "reason", "state")
                                      if k in row} for row in result.get("outcomes", [])][:200]
                entry["status"] = "applied"
                self._note_proposal_result(state, result)
                if entry["outcomes"] != said:
                    refused = [f"{row.get('skill')} ({row.get('reason') or 'not applied'})"
                               for row in entry["outcomes"] if not row.get("ok")]
                    self._audit(entry, f"approved skill changes applied: {', '.join(entry['targets']) or 'none'}"
                                + (f"; not applied: {', '.join(refused)}" if refused else ""))
                self._save(state)
                return {**result, "ok": True, "status": "applied", "ledger_id": entry["id"]}
            except Exception:
                logger.warning("the approved skill changes could not be journaled", exc_info=True)
                if entry is not None:
                    entry["status"] = "partial_recovery"
                    with contextlib.suppress(Exception):
                        self._save(state)
                return {"ok": False, "status": "partial_recovery", "reason": "proposal_journal_unavailable"}

    @staticmethod
    def _proposal_entry(state: dict, ids: list[str], before: dict) -> tuple[dict, list | None]:
        """The journal entry for these approved proposals, and the outcomes already on record:
        the last entry again when the same proposals are still being refused."""
        last = next((row for row in reversed(state["ledger"]) if row.get("operation") == "approved_proposals"), None)
        if last is not None and ids and last.get("proposal_ids") == ids and not any(
                row.get("ok") for row in last.get("outcomes", [])):
            last |= {"before": before, "status": "in_progress"}
            return last, last.get("outcomes")
        entry = {"id": uuid.uuid4().hex[:16], "at": _now(), "operation": "approved_proposals",
                 "actor": "owner", "card_id": None, "targets": [], "before": before,
                 "after": None, "proposal_ids": ids, "status": "in_progress"}
        state["ledger"].append(entry)
        return entry, None

    def _note_proposal_result(self, state: dict, result: dict) -> bool:
        """Put the outcomes in today's pass report; whether that changed anything."""
        report = state.get("last_report")
        if not isinstance(report, dict) or report.get("date") != datetime.now(UTC).date().isoformat():
            return False
        known = report.get("proposals")
        report["proposals"] = {
            key: [_public_token(item) for item in result.get(key, [])][:200]
            for key in ("applied", "rejected", "stale", "failed")
        }
        report["proposals"]["outcomes"] = [
            {key: (row[key] if key == "ok" and isinstance(row[key], bool) else _public_token(row[key]))
             for key in ("skill", "ok", "reason", "state") if key in row}
            for row in result.get("outcomes", []) if isinstance(row, dict)
        ][:200]
        if report["proposals"] == known:
            return False
        if report["proposals"]["outcomes"] and report.get("id"):
            self._amend_report(report["id"], changes=report["proposals"]["outcomes"])
        return True

    def _capture(self, targets: list[dict], *, label: str) -> tuple[str, str]:
        """Write a bounded, verified recovery tar before any filesystem mutation."""
        if self.backup_dir.is_symlink():
            raise ValueError("backup_unavailable")
        self.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup_id = uuid.uuid4().hex[:16]
        target = self.backup_dir / f"{backup_id}.tar.gz"
        try:
            return backup_id, self._write_backup(target, targets, label=label)
        except Exception:
            target.unlink(missing_ok=True)  # a part of a snapshot is not a snapshot
            raise

    def _write_backup(self, target: Path, targets: list[dict], *, label: str) -> str:
        manifest: dict[str, str] = {}
        modes: dict[str, int] = {}
        total = 0
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as archive:
            for item in targets:
                source = Path(item["path"])
                if source.is_symlink() or not source.is_dir():
                    raise ValueError("source_unavailable")
                for path in sorted(source.rglob("*")):
                    if path.is_symlink():
                        raise ValueError("linked_source")
                    if path.is_dir():
                        continue
                    if any(part in _FILE_EXCLUDES for part in path.relative_to(source).parts):
                        raise ValueError("backup_excluded_artifacts")
                    if not path.is_file():
                        raise ValueError("unsafe_backup_source")
                    if len(manifest) >= _MAX_FILES:
                        raise ValueError("backup_too_large")
                    if path.stat().st_size > _MAX_BYTES - total:
                        raise ValueError("backup_too_large")
                    with path.open("rb") as handle:
                        data = handle.read(_MAX_BYTES - total + 1)
                    total += len(data)
                    if total > _MAX_BYTES:
                        raise ValueError("backup_too_large")
                    bucket = item.get("bucket", "skills")
                    key = item.get("key", item["name"])
                    member = f"{bucket}/{key}/{path.relative_to(source).as_posix()}"
                    info = tarfile.TarInfo(member)
                    info.size = len(data)
                    mode = stat.S_IMODE(path.stat().st_mode)
                    if mode & ~0o777:
                        raise ValueError("unsafe_backup_mode")
                    info.mode = mode
                    archive.addfile(info, io.BytesIO(data))
                    manifest[member] = hashlib.sha256(data).hexdigest()
                    modes[member] = mode
                if item.get("fingerprint") and source_snapshot(source).fingerprint != item["fingerprint"]:
                    raise ValueError("source_drifted")
                if item.get("tree_revision") and _tree_revision(source) != item["tree_revision"]:
                    raise ValueError("source_drifted")
                if item.get("identity") and _identity(source) != item["identity"]:
                    raise ValueError("source_drifted")
            body = json.dumps({"label": label, "files": manifest, "modes": modes}, sort_keys=True).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self._verify_backup(target, digest)
        return digest

    def _unpack_backup(self, target: Path, digest: str, stage: Path) -> tuple[dict, dict]:
        """Verify the recovery tar and unpack it into the empty directory *stage*.

        The tar is only ever read through ``archive_safe``: it refuses unsafe names, links
        and special members, enforces the member and byte caps, and tar metadata never
        chooses a destination. File modes travel in the digest-bound manifest, not in tar
        headers, because ``archive_safe`` writes plain regular files.
        """
        if target.is_symlink() or not target.is_file() or target.stat().st_size > _MAX_BYTES * 2:
            raise ValueError("backup_unavailable")
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("backup_corrupt")
        limits = archive_safe.ArchiveLimits(max_members=_MAX_FILES + 1, max_bytes=_MAX_BYTES + _MAX_JSON)
        try:
            written = archive_safe.extract_tar_path(target, stage, limits=limits, compression="gz")
        except archive_safe.ArchiveRejected as exc:
            raise ValueError("backup_corrupt" if "corrupt" in str(exc) else "backup_unsafe") from exc
        names = {"/".join(parts) for parts in written}
        manifest_path = stage / "manifest.json"
        if "manifest.json" not in names or manifest_path.stat().st_size > _MAX_JSON:
            raise ValueError("backup_corrupt")
        try:
            manifest = json.loads(manifest_path.read_bytes())
            files = manifest["files"]
            modes = manifest["modes"]
        except (ValueError, KeyError, TypeError, UnicodeError) as exc:
            raise ValueError("backup_corrupt") from exc
        if not isinstance(files, dict) or not isinstance(modes, dict):
            raise ValueError("backup_corrupt")
        if set(files) != names - {"manifest.json"} or set(modes) != set(files):
            raise ValueError("backup_corrupt")
        for name, expected in files.items():
            parts = name.split("/")
            if not name.startswith(("skills/", "archives/")) or len(parts) < 3:
                raise ValueError("backup_corrupt")
            path = stage.joinpath(*parts)
            if path.stat().st_size > _MAX_BYTES:
                raise ValueError("backup_unsafe")
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("backup_corrupt")
            mode = modes[name]
            if not isinstance(mode, int) or isinstance(mode, bool) or mode < 0 or mode & ~0o777:
                raise ValueError("backup_unsafe")
        manifest_path.unlink()
        return files, modes

    def _verify_backup(self, target: Path, digest: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="curator-verify-", dir=self.state_dir,
                                         ignore_cleanup_errors=True) as stage:
            files, _modes = self._unpack_backup(target, digest, Path(stage))
        return files

    def _moved_folders(self, plan: dict, state: dict) -> list[Path]:
        """Every skill folder that applying ``plan`` takes out of a skills folder or puts into
        one. Empty for an act that touches no installed skill's files (a purge or a backup
        reads and writes the archive only)."""
        operation, args, targets = plan["operation"], plan["args"], plan["targets"]
        if operation in _RETIRES:
            return [Path(row["path"]) for row in targets if row.get("action") != "stale"]
        if operation == "restore":
            rows = [state["archives"][row["id"]] for row in targets]
            return [Path(row["source_parent"]) / row["name"] for row in rows]
        if operation != "rollback":
            return []
        backup_id = args.get("backup_id") or (None if args.get("ledger_id") else targets[0]["id"])
        if backup_id is None:
            original = next(row for row in state["ledger"] if row["id"] == args["ledger_id"])
            if original["operation"] in _RETIRES:
                returns, _revived, _stay = self._returning(original, state)
                return [item["place"] for item in returns if item["folder"] is not None]
            if original["operation"] == "restore":
                return [self._skill(original["targets"][0])[2]]
            backup_id = original.get("receipt", {}).get("backup_id")
            if original["operation"] not in {"purge", "rollback"} or backup_id is None:
                return []                               # a pin, a pause, an adoption
        record = state["backups"][backup_id]
        saved = record.get("skills", {})
        moved = [Path(row["parent"]) / name for name, row in saved.items() if name not in self.loader.skills]
        if record.get("scope") == "managed_slice":
            beside, _archives = self._outside(record)
            moved += [self._skill(name)[2] for name in sorted(self.loader.skills)
                      if name not in saved and name not in beside and self._managed(name, state)]
        return moved

    def _apply(self, plan: dict, state: dict, *, card_id: str | None, actor: str) -> dict:
        """:meth:`_apply_recorded`, inside a skill ledger pass when it moves skills (H346):
        their whole skills folder and each of them are recorded first, and without that
        nothing is moved."""
        moved = self._moved_folders(plan, state)
        if not moved:
            return self._apply_recorded(plan, state, card_id=card_id, actor=actor)
        with contextlib.ExitStack() as record:
            try:
                record.enter_context(mutation_ledger.ledger().tree_pass(
                    moved, f"curator_{plan['operation']}", actor=actor,
                    approvals=getattr(self.loader, "_approval_store", None)))
            except mutation_ledger.SkillLedgerError:
                logger.warning("curator %s refused: the skill ledger could not record it", plan["operation"],
                               exc_info=True)
                return {"ok": False, "status": "refused", "reason": "ledger_unavailable"}
            return self._apply_recorded(plan, state, card_id=card_id, actor=actor)

    def _apply_recorded(self, plan: dict, state: dict, *, card_id: str | None, actor: str) -> dict:
        operation = plan["operation"]
        ledger_id = uuid.uuid4().hex[:16]
        entry = {"id": ledger_id, "at": _now(), "operation": operation, "actor": actor,
                 "card_id": card_id, "targets": [x.get("name") for x in plan["targets"]],
                 "target_ids": [x.get("id") or x.get("archive_id") for x in plan["targets"]],
                 "before": [x.get("fingerprint") for x in plan["targets"]],
                 "after": None, "status": "in_progress"}
        reasons = self._reasons(plan)
        if reasons:
            entry["reasons"] = reasons
        if operation == "rollback" and entry["target_ids"][0] in state["backups"]:
            entry["restores"] = "backup"        # what it moves is in ``unfinished`` before the first move
        previous_run = state["last_run"]
        self._sweep(state)
        state["ledger"].append(entry)
        self._save(state)  # durable intent before any effect
        outcome: dict = {}
        refused = ""
        try:
            outcome = self._effect(plan, state, entry)
            usage_path = getattr(self.usage, "path", None)
            if usage_path is not None and Path(usage_path).exists():
                self._seen_usage = True
            entry["after"] = outcome.get("after", [])
            entry["receipt"] = {key: value for key, value in outcome.items()
                                if key in _RECEIPT}
            if "reasons" in outcome:
                entry["reasons"] = outcome["reasons"]  # what was done, not what was planned
            entry["status"] = "applied"
            if card_id:
                state["requests"][card_id]["status"] = "applied"
            state["unfinished"] = None
            self._save(state)
            result = {"ok": True, "status": "applied", "ledger_id": ledger_id, **outcome}
        except _NothingChanged as exc:
            state["unfinished"] = None
            refused = exc.said
            entry["status"], entry["reason"] = "refused", str(exc)
            with contextlib.suppress(Exception):
                self._save(state)
            result = {"ok": False, "status": "refused", "reason": exc.code, "detail": str(exc),
                      "ledger_id": ledger_id}
        except Exception:
            logger.warning("curator %s did not finish; its journal entry is %s", operation, ledger_id, exc_info=True)
            entry["status"] = "partial_recovery"
            self._settled = False       # what is still taken out is put back at the next look
            with contextlib.suppress(Exception):
                self._save(state)
            result = {"ok": False, "status": "partial_recovery", "reason": "mutation_incomplete", "ledger_id": ledger_id}
        result["audited"] = self._audit(entry, refused or "; ".join(
            f"{row['name']}: {row['reason']}" for row in entry.get("reasons", [])))
        if operation in _PASSES:
            result["report_id"] = self._write_report(plan, state, entry, outcome, previous_run)
        return result

    @staticmethod
    def _reasons(plan: dict) -> list[dict]:
        """Why each skill of a retirement is retired: the pass's own measure, or the owner's words."""
        if plan["operation"] in _PASSES:
            return [{key: row[key] for key in ("name", "action", "reason")} for row in plan["targets"]]
        if plan["operation"] == "archive":
            said = str(plan["args"].get("reason") or "").strip()
            why = f"retired by you: {said}" if said else "retired by you"
            return [{"name": row["name"], "action": "archive", "reason": why} for row in plan["targets"]]
        if plan["operation"] == "rollback":
            return [{**row, "action": "rollback"} for row in plan["targets"][0]["changes"]]
        return []

    def _audit(self, entry: dict, why: str) -> bool:
        """One signed intent-log record per change (H347). The journal is the source; a log
        that cannot be written is said (``audited``), never hidden."""
        try:
            log = self.audit() if callable(self.audit) else None
            record = getattr(log, "record", None)
            if not callable(record):
                return False
            record(actor=str(entry["actor"]), action=f"skill.curator.{entry['operation']}",
                   why=(why or f"curator {entry['operation']}")[:1000], cause="skills.curator",
                   metadata={"ledger_id": entry["id"], "status": entry["status"], "card_id": entry.get("card_id"),
                             "targets": [str(name) for name in entry["targets"] if name][:50],
                             "snapshot_id": entry.get("snapshot_id")})
            return True
        except Exception:
            logger.warning("curator change %s is not in the intent log", entry["id"], exc_info=True)
            return False

    # ── run reports (H604) ───────────────────────────────────────────────────

    def _write_report(self, plan: dict, state: dict, entry: dict, outcome: dict, previous_run: str | None) -> str | None:
        """``reports/<id>/run.json`` and ``REPORT.md``: what the pass did, readable afterwards."""
        mine = entry.get("pending_archive_ids", [])
        by_name = {row["name"]: key for key, row in state["archives"].items() if key in mine}
        reasons = entry.get("reasons", [])
        if entry["status"] != "applied":  # cut short: only what is in the archive was retired
            reasons = [row for row in reasons if row["name"] in by_name]
        report = {
            "version": 1, "id": entry["id"], "at": entry["at"], "finished_at": _now(),
            "operation": entry["operation"], "actor": entry["actor"], "card_id": entry["card_id"],
            "status": entry["status"], "problem": entry.get("reason"),
            "snapshot_id": entry.get("snapshot_id"), "considered": plan.get("considered", 0),
            "retired": [{"name": row["name"], "reason": row["reason"], "archive_id": by_name.get(row["name"])}
                        for row in reasons if row["action"] == "archive"],
            "stale": [{"name": row["name"], "reason": row["reason"]} for row in reasons if row["action"] == "stale"],
            "kept": [*(plan.get("kept") or []), *(outcome.get("kept") or [])][:500],
            "renames": self._renames(previous_run), "changes": [], "rolled_back": None,
        }
        try:
            self._save_report(report)
            for old in self._reports()[_REPORTS:]:
                shutil.rmtree(self.report_dir / old["id"])
            return entry["id"]
        except (OSError, ValueError):
            logger.warning("the report of curator pass %s could not be written", entry["id"], exc_info=True)
            return None

    def _save_report(self, report: dict) -> None:
        folder = self.report_dir / report["id"]
        if self.report_dir.is_symlink() or folder.is_symlink():
            raise ValueError("report_unavailable")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._write_private(folder / "run.json", json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8"))
        self._write_private(folder / "REPORT.md", report_markdown(report).encode("utf-8"))

    def _report(self, report_id: str) -> dict | None:
        if not re.fullmatch(r"[0-9a-f]{16}", report_id):
            return None
        path = self.report_dir / report_id / "run.json"
        try:
            if path.parent.is_symlink() or path.is_symlink() or path.stat().st_size > _MAX_JSON:
                return None
            report = json.loads(path.read_bytes())
        except (OSError, ValueError, UnicodeError):
            return None
        return report if isinstance(report, dict) and report.get("id") == report_id else None

    def _reports(self) -> list[dict]:
        if self.report_dir.is_symlink() or not self.report_dir.is_dir():
            return []
        found = (self._report(folder.name) for folder in self.report_dir.iterdir())
        return sorted((row for row in found if row), key=lambda row: str(row.get("at")), reverse=True)

    def _amend_report(self, report_id: str, **fields: Any) -> None:
        report = self._report(str(report_id))
        if report is None:
            return
        try:
            self._save_report({**report, **fields})
        except (OSError, ValueError):
            logger.warning("the report of curator pass %s could not be updated", report_id, exc_info=True)

    def _renames(self, since: str | None) -> list[dict]:
        """Which skill took another's place since the previous pass (an applied consolidation)."""
        try:
            return consolidation_renames(self.batches() if callable(self.batches) else [], since)
        except Exception:
            logger.warning("skill batches could not be read for the curator report", exc_info=True)
            return []

    # ── the snapshot before a pass (H604) ────────────────────────────────────

    def _keep_backup(self, state: dict, backup_id: str, row: dict) -> None:
        """List a captured tar durably before what it protects changes. A tar the journal
        cannot name is deleted: nothing would ever list, use or drop it."""
        state["backups"][backup_id] = row
        try:
            self._save(state)
        except Exception as exc:
            state["backups"].pop(backup_id)
            (self.backup_dir / f"{backup_id}.tar.gz").unlink(missing_ok=True)
            raise _SnapshotRefused(_refusal(exc)) from exc

    def _snapshot_before(self, state: dict, entry: dict, targets: list[dict]) -> str | None:
        """Save the managed skills, whole and verified, before a pass changes any of them.

        Older archives are not copied (a pass never touches them), and neither is a skill the
        pass cannot judge; both are named, so a rollback leaves them alone. Any failure stops
        the pass before its first change. ``None``: there is no managed skill to save."""
        saved: dict[str, dict] = {}
        selected, beside = [], {}
        for name in sorted(self.loader.skills):
            rec = self._usage(name) or {}
            if rec.get("origin") != ORIGIN_AGENT and name not in state["adopted"]:
                continue
            try:
                skill, digest, path = self._skill(name)
                self._backup_source_ok(path)
                row = {"fingerprint": digest, "tree_revision": _tree_revision(path), "identity": _identity(path)}
            except (OSError, ValueError) as exc:
                beside[name] = str(exc) if isinstance(exc, ValueError) else "source_unavailable"
                continue
            if not self._managed(name, state):
                beside[name] = "changed_since_adoption"
                continue
            selected.append({"name": name, "path": str(path), **row})
            saved[name] = {**row, "parent": str(path.parent), "usage": self._usage(name),
                           "approved": self._approved(skill)}
        if any(saved.get(row["name"], {}).get("tree_revision") != row["tree_revision"] for row in targets):
            raise _SnapshotRefused("source_drifted")
        if not saved:
            return None
        try:
            snapshot_id, digest = self._capture(selected, label="before-pass")
        except (OSError, ValueError, tarfile.TarError) as exc:
            raise _SnapshotRefused(str(exc) if isinstance(exc, ValueError) else "backup_unavailable") from exc
        entry["snapshot_id"] = snapshot_id
        try:
            self._keep_backup(state, snapshot_id, {
                "at": _now(), "digest": digest, "scope": "managed_slice", "created_by_ledger_id": entry["id"],
                "reason": f"before the curator {entry['operation']} {entry['id']}",
                "before_pass": True,  # nosec B105 - a pass of the curator, not a password
                "skills": saved, "archives": {},
                "outside": {"skills": beside, "archives": sorted(state["archives"])},
                "state_snapshot": {key: copy.deepcopy(state[key])
                                   for key in ("paused", "adopted", "last_run", "last_report", "run_count")}})
        except _SnapshotRefused:
            entry.pop("snapshot_id")
            raise
        return snapshot_id

    def _drop_old_snapshots(self, state: dict) -> None:
        """Keep the newest automatic snapshots, and that of a pass which was cut short after
        it took something: until that is undone, nothing else names what it moved."""
        needed = {row["snapshot_id"] for row in self._cut_short(state)}
        mine = sorted((row["at"], key) for key, row in state["backups"].items()
                      if row.get("before_pass") and key not in needed)
        for _at, key in mine[:-_PASS_SNAPSHOTS]:
            with contextlib.suppress(OSError):
                (self.backup_dir / f"{key}.tar.gz").unlink(missing_ok=True)
                state["backups"].pop(key)

    def _approved(self, skill) -> bool:
        return bool(self.loader.owner_standing(skill).get("approved"))

    def _effect(self, plan: dict, state: dict, entry: dict) -> dict:
        operation, args, targets = plan["operation"], plan["args"], plan["targets"]
        if operation in {"pause", "resume"}:
            prior_paused = state["paused"]
            state["paused"] = operation == "pause"
            return {"after": [state["paused"]], "prior_paused": prior_paused}
        if operation in {"pin", "unpin"}:
            prior_usage = {targets[0]["name"]: self._usage_slice(targets[0]["name"])}
            self.usage.pin(targets[0]["name"], operation == "pin")
            return {"after": [operation == "pin"], "prior_usage": prior_usage}
        if operation == "adopt":
            for target in targets:
                state["adopted"][target["name"]] = target["fingerprint"]
            return {"after": [x["fingerprint"] for x in targets]}
        if operation == "backup":
            active = [x for x in targets if "archive_id" not in x]
            archived = [x for x in targets if "archive_id" in x]
            selected = [{"name": x["name"], "fingerprint": x["fingerprint"],
                         "tree_revision": x["tree_revision"], "identity": x["identity"],
                         "path": str(self._skill(x["name"])[2])} for x in active]
            selected += [{"name": x["name"], "key": x["archive_id"], "bucket": "archives",
                          "fingerprint": x["fingerprint"], "tree_revision": x["tree_revision"],
                          "identity": x["identity"],
                          "path": str(self.archive_dir / state["archives"][x["archive_id"]]["folder"])}
                         for x in archived]
            backup_id, digest = self._capture(selected, label="manual")
            self._keep_backup(state, backup_id, {"at": _now(), "digest": digest, "scope": "managed_slice",
                                            "created_by_ledger_id": entry["id"],
                                            "reason": str(args.get("reason", ""))[:120],
                                            "skills": {x["name"]: {"fingerprint": x["fingerprint"],
                                                                      "tree_revision": x["tree_revision"],
                                                                      "identity": x["identity"],
                                                                      "parent": str(self._skill(x["name"])[2].parent),
                                                                      "usage": self._usage(x["name"])} for x in active},
                                            "archives": {x["archive_id"]: state["archives"][x["archive_id"]] for x in archived},
                                            "outside": {"skills": {}, "archives": [row["id"] for row in plan["kept"]]},
                                            "state_snapshot": {key: copy.deepcopy(state[key]) for key in ("paused", "adopted", "last_run", "last_report", "run_count")}})
            return {"backup_id": backup_id, "after": [digest], **({"kept": plan["kept"]} if plan["kept"] else {})}
        if operation in {"archive", "prune", "run"}:
            archived, stale, archive_ids, done, late = [], [], [], [], []
            why = {row["name"]: row for row in entry.get("reasons", [])}
            snapshot_id = self._snapshot_before(state, entry, targets) if operation in _PASSES else None
            prior_usage = {target["name"]: self._usage_slice(target["name"]) for target in targets}
            prior_run = {"last_run": state["last_run"], "run_count": state["run_count"],
                         "last_report": copy.deepcopy(state.get("last_report"))}
            for target in targets:
                name = target["name"]
                # Under the lock a pin or a use takes: one that lands after the pass judged the
                # skill still keeps it (H349 review M4).
                with self.usage.removal([name], respect_pins=True) as held:
                    if held.blocked or _fingerprint(self._usage(name) or {}) != target["usage"]:
                        if operation == "archive":
                            raise ValueError("source_drifted")
                        late.append({"name": name, "code": "changed_during_pass",
                                     "reason": "it was used or pinned while the pass ran"})
                        continue
                    if target.get("action") == "stale":
                        self.usage.set_state(name, STATE_STALE)
                        stale.append(name)
                    else:
                        try:
                            archive_ids.append(self._archive_one(target, state, entry, why[name]["reason"]))
                        except _NotMoved:
                            if operation == "archive":
                                raise
                            late.append({"name": name, "code": "folder_in_use",
                                         "reason": "its folder could not be moved; is it open in another program?"})
                            continue
                        archived.append(name)
                    done.append(why[name])
            if operation == "run":
                for row in plan.get("kept", []):
                    if row["code"] == "restored":
                        self.usage.settle_restore(row["name"], _now())
                state["last_report"] = {"date": datetime.now(UTC).date().isoformat(), "id": entry["id"],
                                        "lifecycle": {"considered": plan.get("considered", len(targets)),
                                                      "stale": list(stale),
                                                      "archived": list(archived)},
                                        "proposals": None}
                state["last_run"] = _now()
                state["run_count"] += 1
            if operation in _PASSES:
                self._drop_old_snapshots(state)
            return {"archived": archived, "stale": stale, "archive_ids": archive_ids,
                    "prior_usage": prior_usage, "prior_run": prior_run, "snapshot_id": snapshot_id,
                    "reasons": done, "kept": late, "after": archived + stale}
        if operation == "restore":
            target = targets[0]
            record = state["archives"][target["id"]]
            place = Path(record["source_parent"]) / record["name"]
            out = self._bring_back([{"name": record["name"], "key": target["id"], "place": place,
                                     "folder": self.archive_dir / record["folder"], "from_snapshot": False,
                                     "tree_revision": record["tree_revision"], "fingerprint": record["fingerprint"],
                                     "archived": True, "approved": bool(record.get("approved")),
                                     "state": STATE_ACTIVE}], {}, state)
            return {"archive_ids": [target["id"]], **out}
        if operation == "purge":
            captures = []
            there = [target for target in targets if target["tree_revision"]]
            for target in there:
                record = state["archives"][target["id"]]
                captures.append({"name": record["name"], "key": target["id"], "bucket": "archives",
                                 "fingerprint": target["fingerprint"], "tree_revision": target["tree_revision"],
                                 "path": str(self.archive_dir / record["folder"])})
            backup_id = None
            if captures:
                backup_id, digest = self._capture(captures, label="pre-purge")
                self._keep_backup(state, backup_id, {
                    "at": _now(), "digest": digest, "scope": "archives", "reason": "pre-purge", "skills": {},
                    # A damaged one is saved as it is now, and no approval of the owner covers those bytes.
                    "archives": {x["id"]: {**state["archives"][x["id"]], **({
                        "fingerprint": x["fingerprint"], "tree_revision": x["tree_revision"], "approved": False}
                        if x.get("damaged") else {})} for x in there}})
            if any(not _holds(self.archive_dir / target["id"], target["tree_revision"]) for target in there):
                raise ValueError("archive_drifted")
            kept = []
            for target in targets:
                key = target["id"]
                if not target["tree_revision"]:         # its folder is gone: there is only the row
                    state["archives"].pop(key)
                    self._save(state)
                    continue
                # Off the list before it is deleted: a crash leaves bytes to sweep, not a row
                # that names a folder which is gone.
                row = state["archives"].pop(key)
                state["leftovers"].append(key)
                self._save(state)
                if _discard(self.archive_dir / key):
                    state["leftovers"].remove(key)
                    continue
                state["leftovers"].remove(key)
                state["archives"][key] = row
                kept.append({"name": target["name"], "id": key, "code": "folder_in_use",
                             "reason": "its archive folder could not be deleted; is it open in another program?"})
            if len(kept) == len(targets) and backup_id:
                state["backups"].pop(backup_id)
                (self.backup_dir / f"{backup_id}.tar.gz").unlink(missing_ok=True)
                raise _NotMoved()
            still = {row["id"] for row in kept}
            entry["targets"] = [target["name"] for target in targets if target["id"] not in still]
            entry["target_ids"] = [target["id"] for target in targets if target["id"] not in still]
            return {**({"backup_id": backup_id} if backup_id else {}), "kept": [*kept, *plan["kept"]], "after": []}
        if operation == "rollback":
            return self._rollback(args, state, journal_id=entry["id"])
        raise ValueError("invalid_operation")

    def _archive_one(self, target: dict, state: dict, entry: dict, reason: str) -> str:
        """Move one judged skill into the recoverable archive; its row says why and how it stood."""
        name = target["name"]
        skill, digest, source = self._skill(name)
        if digest != target["fingerprint"] or _tree_revision(source) != target["tree_revision"]:
            raise ValueError("source_drifted")
        archive_id = self._shelve(name, skill, digest, source, state, reason, entry=entry)
        state["clocks"].pop(name, None)
        return archive_id

    def _shelve(self, name: str, skill, digest: str, source: Path, state: dict, reason: str, *,
                entry: dict | None = None, parent: Path | None = None, approved: bool | None = None) -> str:
        """Move a skill to the archive. Its row is on disk before the move, so a crash right
        after it leaves a skill that is listed and can be restored."""
        archive_id = uuid.uuid4().hex[:16]
        dest = self.archive_dir / archive_id
        state["archives"][archive_id] = {"name": name, "folder": archive_id, "at": _now(),
                                         "fingerprint": digest, "source_parent": str(parent or source.parent),
                                         "tree_revision": _tree_revision(source), "identity": _identity(source),
                                         "reason": reason,
                                         "approved": self._approved(skill) if approved is None else approved,
                                         "origin": (self._usage(name) or {}).get("origin", "unknown")}
        if entry is not None:
            entry.setdefault("pending_archive_ids", []).append(archive_id)
            entry.setdefault("pending_names", {})[archive_id] = name
        try:
            self._save(state)
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            _move_tree(source, dest)
        except Exception as exc:
            state["archives"].pop(archive_id)
            if entry is not None:
                entry["pending_archive_ids"].remove(archive_id)
                entry["pending_names"].pop(archive_id)
            if dest.is_dir():
                state["leftovers"].append(archive_id)  # a copy: the skill never left its place
            if isinstance(exc, OSError):
                raise _NotMoved() from exc
            raise
        state["archives"][archive_id]["identity"] = _identity(dest)  # new when it was copied
        self.loader.skills.pop(name, None)
        self.usage.set_state(name, STATE_ARCHIVED)
        return archive_id

    # ── undoing a pass (H604) ────────────────────────────────────────────────

    @staticmethod
    def _interrupted_pass(record: dict, state: dict) -> bool:
        """A pass that was cut short after its snapshot: the snapshot can still undo it."""
        return (record.get("operation") in _PASSES and record.get("status") in {"in_progress", "partial_recovery"}
                and record.get("snapshot_id") in state["backups"])

    def _cut_short(self, state: dict) -> list[dict]:
        """The passes that were cut short after they moved a skill, and are not undone."""
        undone = self._undone(state)
        return [row for row in state["ledger"] if self._interrupted_pass(row, state) and row["id"] not in undone
                and any(key in state["archives"] for key in row.get("pending_archive_ids", []))]

    @staticmethod
    def _undone(state: dict, until: str | None = None) -> set[str]:
        """The passes that are undone now, or were just before the entry *until* was made."""
        undone: set[str] = set()
        passes = {row["id"] for row in state["ledger"] if row.get("operation") in _PASSES}
        for row in state["ledger"]:
            if until is not None and row["id"] == until:
                break
            if row.get("operation") != "rollback" or row.get("status") != "applied":
                continue
            moved = row.get("receipt", {}).get("passes")
            if moved:
                undone = (undone | set(moved["undone"])) - set(moved["in_force"])
            else:  # an entry from before the passes were named in it
                undone |= {(row.get("target_ids") or [None])[0]} & passes
        return undone

    def _passes_after(self, record: dict, state: dict) -> dict:
        """What restoring a whole snapshot does to the passes: those made since it are undone,
        and those undone since it are in force again."""
        made_by = record.get("created_by_ledger_id")
        ids = [row["id"] for row in state["ledger"]]
        since = state["ledger"][ids.index(made_by):] if made_by in ids else []
        now = self._undone(state)
        then = self._undone(state, until=made_by) if since else now
        then |= {row["id"] for row in since if row.get("operation") in _PASSES and row.get("status") == "applied"}
        return {"undone": sorted(then - now), "in_force": sorted(now - then)}

    def _mark_passes(self, passes: dict, journal_id: str) -> None:
        for pass_id in passes["undone"]:
            self._amend_report(pass_id, rolled_back={"at": _now(), "ledger_id": journal_id})
        for pass_id in passes["in_force"]:
            self._amend_report(pass_id, rolled_back=None)

    def _returning(self, record: dict, state: dict) -> tuple[list[dict], dict[str, str], list[dict]]:
        """What undoing a retirement brings back, and from where; then the skills it only marked
        stale, with the state each had; then those it leaves alone, and why. Raises when one of
        them cannot come back.

        What the owner did to a skill since stands: one restored, or retired again, by itself
        is left as it is, and so is one an unfinished pass never moved."""
        receipt = record.get("receipt") or {}
        snapshot_id = record.get("snapshot_id")
        saved_skills = (state["backups"].get(snapshot_id) or {}).get("skills", {})
        if record["status"] == "applied":
            taken = list(zip(receipt.get("archived", []), receipt.get("archive_ids", []), strict=True))
            stale = receipt.get("stale", [])
        else:
            taken = [(name, key) for key, name in record.get("pending_names", {}).items()]
            stale = [row["name"] for row in record.get("reasons", []) if row["action"] == "stale"]

        def state_before(name: str) -> str:
            prior = receipt.get("prior_usage", {}).get(name) or saved_skills.get(name, {}).get("usage") or {}
            return prior.get("state") or STATE_ACTIVE

        def saved_files(name: str) -> dict[str, str]:
            return self._members(self._saved_files(snapshot_id, state), "skills", name)

        returns, stay = [], []
        for name, key in taken:
            row, saved = state["archives"].get(key), saved_skills.get(name)
            if row is None and (why := self._left_since(name, key, record, state, (saved or {}).get("tree_revision"))):
                stay.append({"name": name, "code": "left_since", "reason": why})
                continue
            source = {**row, "parent": row["source_parent"]} if row else saved
            if source is None:
                raise ValueError("rollback_conflict")
            revision = source["tree_revision"]
            can_save = saved is not None and saved["tree_revision"] == revision
            place, folder = Path(source["parent"]) / name, self.archive_dir / key
            self._source_parent_allowed(place.parent)
            item = {"name": name, "key": key, "place": place, "folder": folder, "from_snapshot": False,
                    "archived": folder.is_dir() and not folder.is_symlink() and key not in state["leftovers"],
                    "tree_revision": revision, "fingerprint": source["fingerprint"],
                    "approved": bool(source.get("approved")), "state": state_before(name)}
            whole = item["archived"] and _holds(folder, revision)
            back = _holds(place, revision)
            if item["archived"] and not whole and not (
                    (back or can_save) and _only_remains(folder, _files_of(place) if back else saved_files(name))):
                raise ValueError("rollback_conflict")  # somebody changed the archive: not ours to drop
            if back:
                item["folder"] = None  # an earlier undo, or the pass itself, died around this move
            elif self._installed(name) and Path(self.loader.skills[name].path) != place:
                raise ValueError("destination_occupied")
            elif not whole and not can_save:
                raise ValueError("rollback_conflict")
            else:
                item["from_snapshot"] = not whole
                if place.exists() or place.is_symlink():
                    try:
                        self._place_free(place, _files_of(folder) if whole else saved_files(name))
                    except ValueError as exc:
                        raise ValueError(str(exc) if whole else "rollback_conflict") from exc
            returns.append(item)
        revived = {}
        for name in stale:
            if name in self.loader.skills and (self._usage(name) or {}).get("state") == STATE_STALE \
                    and state_before(name) != STATE_STALE:
                revived[name] = state_before(name)
        return returns, revived, stay

    def _left_since(self, name: str, key: str, record: dict, state: dict, revision: str | None) -> str:
        """Why a skill whose archive *key* is off the list stays as it is: it was given back, or a
        skill of its name is installed or retired since. Empty when nobody dealt with it."""
        ids = [row["id"] for row in state["ledger"]]
        for row in state["ledger"][ids.index(record["id"]) + 1:]:
            if row.get("status") == "applied" and (
                    row.get("operation") == "restore" and key in row.get("target_ids", [])
                    or key in row.get("receipt", {}).get("removed_archives", [])):
                return "was given back since, and stays as it is now"
        if self._installed(name):
            return ("is already back in its place" if _holds(Path(self.loader.skills[name].path), revision) else
                    "does not come back: its archive was deleted, and another skill has its name now")
        if any(other["name"] == name for other in state["archives"].values()):
            return "was retired again since, and stays in the archive"
        return ""

    def _bring_back(self, returns: list[dict], revived: dict[str, str], state: dict, *,
                    snapshot_id: str | None = None) -> dict:
        """Move retired skills back to their places: every one, or none when a step fails.

        An archive that cannot be renamed (its folder is open in another program, or in a
        read-only parent) is copied and stays whole until every skill is back; only then is it
        deleted, now or by a later act. At no moment is a skill in neither place."""
        started: list[tuple[Path, Path, bool]] = []   # source, place, whether the source is still there
        cleared: list[tuple[Path, Path]] = []
        before = {name: (self._usage(name) or {}).get("state")
                  for name in [*(item["name"] for item in returns), *revived]}
        with tempfile.TemporaryDirectory(prefix="curator-rollback-", dir=self.state_dir,
                                         ignore_cleanup_errors=True) as stage_name:
            stage = Path(stage_name)
            if any(item["from_snapshot"] for item in returns):
                files, modes = self._unpack_backup(self.backup_dir / f"{snapshot_id}.tar.gz",
                                                   state["backups"][snapshot_id]["digest"], stage)
                for member in files:
                    os.chmod(stage.joinpath(*member.split("/")), modes[member])
            try:
                for item in returns:
                    if item["folder"] is None:
                        continue  # already in its place
                    source, place = stage / "skills" / item["name"] if item["from_snapshot"] else item["folder"], item["place"]
                    if not _holds(source, item["tree_revision"]):
                        raise ValueError("source_drifted")
                    if not self._place_free(place, _files_of(source) if place.exists() else {}):
                        cleared.append((self._clear(place), place))
                    place.parent.mkdir(parents=True, exist_ok=True)
                    started.append((source, place, _move_tree(source, place, keep=True) or item["from_snapshot"]))
                # Only the lifecycle state: a pass never changes a pin, so undoing one does not
                # either. In one save: each save writes the rows of the whole library.
                self.usage.restore_states({name: old for name, old in [
                    *((item["name"], item["state"]) for item in returns), *revived.items()] if before[name] is not None})
                for item in returns:
                    self._approve_again(item)
                self._rediscover()
                if any(item["name"] not in self.loader.skills for item in returns):
                    raise ValueError("restore_not_loaded")
            except Exception as exc:
                logger.warning("retired skills could not all come back; putting them where they were", exc_info=True)
                stuck = self._take_back(started, cleared)
                for item in returns:
                    if item["folder"] is not None and not item["place"].exists():
                        self.loader.skills.pop(item["name"], None)
                self.usage.restore_states({name: old for name, old in before.items() if old is not None})
                self._rediscover()
                if stuck:
                    raise RuntimeError(f"still in their places: {', '.join(stuck)}") from exc
                raise _NothingChanged(_refusal(exc)) from exc
        for aside, _place in cleared:
            shutil.rmtree(aside, ignore_errors=True)
        for name in [*(item["name"] for item in returns), *revived]:
            state["clocks"][name] = _now()  # its idle clock starts again
        gone = [item["key"] for item in returns if state["archives"].pop(item["key"], None) is not None]
        for item in returns:
            folder = self.archive_dir / item["key"]
            if item["archived"] and folder.is_dir() and not _discard(folder):
                state["leftovers"].append(item["key"])
        return {"removed_archives": gone,
                "restored_identity": {item["name"]: _identity(item["place"]) for item in returns},
                "after": [item["fingerprint"] for item in returns]}

    @staticmethod
    def _clear(place: Path) -> Path:
        try:
            return _set_aside(place)
        except OSError as exc:
            raise ValueError("folder_in_the_way") from exc

    @staticmethod
    def _take_back(started: list[tuple[Path, Path, bool]], cleared: list[tuple[Path, Path]]) -> list[str]:
        """Take skills out of the places they were brought to; the names that could not be.
        A copy is deleted only while what it was copied from is still there."""
        stuck = []
        for source, place, still_there in reversed(started):
            try:
                if still_there and source.is_dir():
                    if not _discard(place):
                        raise _NotMoved()
                else:
                    _move_tree(place, source)
            except (OSError, ValueError):
                stuck.append(place.name)
        for aside, place in cleared:
            with contextlib.suppress(OSError):
                os.rename(aside / place.name, place)
                aside.rmdir()
        return stuck

    def _approve_again(self, item: dict) -> None:
        """For exactly the bytes the owner had approved, so does that approval come back (the
        registry drops a missing skill's row at the next discovery)."""
        renew = getattr(self.loader, "restore_standing", None)
        if item["approved"] and callable(renew) and _tree_revision(item["place"]) == item["tree_revision"]:
            renew(item["place"], {"approved": True}, snapshot=source_snapshot(item["place"]))

    @staticmethod
    def _rewind_run(state: dict, original: dict, prior_run: dict) -> None:
        """Undo the run counters, unless a later pass has moved them on."""
        report = state.get("last_report")
        if original.get("operation") == "run" and isinstance(report, dict) and (
                report.get("id") in {None, original["id"]}):
            for key in ("last_run", "run_count", "last_report"):
                state[key] = prior_run.get(key)

    def _rediscover(self) -> None:
        discover = getattr(self.loader, "discover", None)
        if callable(discover):
            discover()

    def _undo_retirement(self, original: dict, state: dict, journal_id: str) -> dict:
        returns, revived, stay = self._returning(original, state)
        snapshot_id = original.get("snapshot_id")
        saved = state["backups"].get(snapshot_id)
        kept: dict = {}
        if saved is None and returns:
            # No snapshot holds these bytes (a single retirement, or an old pass): copy them first.
            rows = {item["key"]: state["archives"][item["key"]] for item in returns}
            backup_id, digest = self._capture([
                {"name": item["name"], "key": item["key"], "bucket": "archives",
                 "path": str(item["folder"] or item["place"])} for item in returns], label="pre-rollback")
            self._keep_backup(state, backup_id, {"at": _now(), "digest": digest, "scope": "archives",
                                                 "reason": "pre-rollback", "skills": {}, "archives": rows})
            kept = {"backup_id": backup_id}
        out = self._bring_back(returns, revived, state, snapshot_id=snapshot_id)
        if original["operation"] in _PASSES:
            prior_run = (original.get("receipt") or {}).get("prior_run") or (saved or {}).get("state_snapshot")
            if prior_run:
                self._rewind_run(state, original, prior_run)
            out["passes"] = {"undone": [original["id"]], "in_force": []}
            self._mark_passes(out["passes"], journal_id)
        return {**kept, **out, **({"kept": stay} if stay else {})}

    def _rollback(self, args: dict, state: dict, *, journal_id: str) -> dict:
        # The exact prior managed slice is captured before any rollback. The source
        # operation is never replayed; only already captured local bytes are restored.
        ledger_id = args.get("ledger_id")
        if ledger_id:
            original = next(row for row in state["ledger"] if row["id"] == ledger_id)
            action = original["operation"]
            receipt = original.get("receipt", {})
            if action in _RETIRES:
                return self._undo_retirement(original, state, journal_id)
            if action in {"pin", "unpin"}:
                name = original["targets"][0]
                current = self._usage_slice(name)
                if current["pinned"] != (action == "pin"):
                    raise ValueError("rollback_conflict")
                prior = receipt["prior_usage"][name]
                if current["exists"]:
                    self.usage.reconcile_controls(name, pinned=prior["pinned"])
                elif prior["exists"]:
                    raise ValueError("usage_unreadable")
                return {"after": [prior["pinned"]],
                        "undo": {"kind": "usage", "name": name, "state": current}}
            if action in {"pause", "resume"}:
                if state["paused"] != (action == "pause"):
                    raise ValueError("rollback_conflict")
                current_paused = state["paused"]
                state["paused"] = receipt["prior_paused"]
                return {"after": [state["paused"]],
                        "undo": {"kind": "pause", "value": current_paused}}
            if action == "adopt":
                current_adopted = {name: state["adopted"].get(name) for name in original["targets"]}
                for target_name in original["targets"]:
                    state["adopted"].pop(target_name, None)
                return {"after": [], "undo": {"kind": "adopt", "values": current_adopted}}
            if action == "rollback" and receipt.get("undo"):
                undo = receipt["undo"]
                if undo["kind"] == "usage":
                    name = undo["name"]
                    before = self._usage_slice(name)
                    if before["exists"]:
                        self.usage.reconcile_controls(name, pinned=undo["state"]["pinned"])
                    elif undo["state"]["exists"]:
                        raise ValueError("usage_unreadable")
                    return {"after": [undo["state"]["pinned"]],
                            "undo": {"kind": "usage", "name": name, "state": before}}
                if undo["kind"] == "pause":
                    before = state["paused"]
                    state["paused"] = undo["value"]
                    return {"after": [state["paused"]], "undo": {"kind": "pause", "value": before}}
                if undo["kind"] == "adopt":
                    before = {name: state["adopted"].get(name) for name in undo["values"]}
                    for name, value in undo["values"].items():
                        if value is None:
                            state["adopted"].pop(name, None)
                        else:
                            state["adopted"][name] = value
                    return {"after": list(undo["values"].values()),
                            "undo": {"kind": "adopt", "values": before}}
            if action in {"purge", "rollback"}:
                return self._rollback({"backup_id": receipt["backup_id"]}, state,
                                      journal_id=journal_id)
            if action == "restore":
                name = original["targets"][0]
                skill, digest, path = self._skill(name)
                if digest != original.get("after", [None])[0]:
                    raise ValueError("rollback_conflict")
                backup_id, backup_digest = self._capture([{"name": name, "path": str(path)}], label="pre-rollback")
                self._keep_backup(state, backup_id, {
                    "at": _now(), "digest": backup_digest, "scope": "named", "reason": "pre-rollback", "archives": {},
                    "skills": {name: {"fingerprint": digest, "tree_revision": _tree_revision(path),
                                      "parent": str(path.parent), "usage": self._usage(name)}}})
                archive_id = self._shelve(name, skill, digest, path, state, "its restore was rolled back")
                return {"backup_id": backup_id, "archive_ids": [archive_id], "after": [digest]}
            raise ValueError("rollback_unsupported")
        backup_id = args.get("backup_id") or max(state["backups"], key=lambda key: state["backups"][key]["at"])
        record = state["backups"][backup_id]
        self._backup_plan(backup_id, record, state)
        archive_path = self.backup_dir / f"{backup_id}.tar.gz"
        active = record.get("skills", {})
        archived = record.get("archives", {})
        beside, beside_archives = self._outside(record)
        current_active = []
        for name in sorted(self.loader.skills):
            if self._managed(name, state) and name not in beside:
                skill, digest, path = self._skill(name)
                current_active.append({"name": name, "path": str(path), "fingerprint": digest,
                                       "tree_revision": _tree_revision(path)})
        current_archived = [{"name": rec["name"], "key": archive_id, "bucket": "archives",
                             "path": str(self.archive_dir / rec["folder"]), "fingerprint": rec["fingerprint"],
                             "tree_revision": rec["tree_revision"]}
                            for archive_id, rec in state["archives"].items() if archive_id not in beside_archives]
        passes = self._passes_after(record, state) if record.get("scope") == "managed_slice" else None
        # The safety copy below names this entry as its maker, so undoing this rollback finds
        # the passes as they are now.
        safety_id, safety_digest = self._capture(current_active + current_archived, label="pre-rollback")
        self._keep_backup(state, safety_id, {"at": _now(), "digest": safety_digest,
                                       "scope": "managed_slice", "reason": "pre-rollback",
                                       "created_by_ledger_id": journal_id,
                                       "skills": {x["name"]: {"fingerprint": x["fingerprint"],
                                                                    "tree_revision": _tree_revision(Path(x["path"])),
                                                                    "identity": _identity(Path(x["path"])),
                                                                    "parent": str(Path(x["path"]).parent),
                                                                    "usage": self._usage(x["name"])} for x in current_active},
                                       "archives": {key: row for key, row in state["archives"].items()
                                                    if key not in beside_archives},
                                       "outside": {"skills": dict.fromkeys(beside, "outside the restored snapshot"),
                                                   "archives": sorted(beside_archives & set(state["archives"]))},
                                       "state_snapshot": {key: copy.deepcopy(state[key]) for key in ("paused", "adopted", "last_run", "last_report", "run_count")}})
        controls = {key: copy.deepcopy(state[key]) for key in ("paused", "adopted", "last_run", "last_report", "run_count", "clocks")}
        usage_before = {name: self._usage(name) for name in
                        {*active, *(row["name"] for row in archived.values())}}
        # Unpack into a private stage through archive_safe (re-verifying every hash).
        # Tar metadata never chooses a destination.
        leftovers = list(state["leftovers"])
        with self._stage(state) as folder:
            stage = Path(folder.name)
            files, modes = self._unpack_backup(archive_path, record["digest"], stage)
            for name in files:
                parts = name.split("/")
                if parts[0] == "skills" and parts[1] not in active:
                    raise ValueError("backup_target_mismatch")
                if parts[0] == "archives" and parts[1] not in archived:
                    raise ValueError("backup_target_mismatch")
                os.chmod(stage.joinpath(*parts), modes[name])
            placed: list[Path] = []
            restored_archive_ids: list[str] = []
            displaced: list[tuple[str, dict]] = []
            displaced_active: list[tuple[Path, Path, dict | None]] = []
            cleared: list[tuple[Path, Path]] = []
            out = [row for row in current_active if row["name"] not in active] if passes is not None else []
            # On disk before the first move: a hub that dies in between puts it all back (``_take_up``).
            state["unfinished"] = note = {
                "ledger_id": journal_id, "stage": stage.name,
                "out": [{"name": row["name"], "hold": f"superseded-skills/{row['name']}", "place": row["path"],
                         "tree_revision": row["tree_revision"], "fingerprint": row["fingerprint"],
                         "usage": self._usage(row["name"]), "approved": self._approved(self.loader.skills[row["name"]])}
                        for row in out],
                "in": [{"place": str(Path(saved["parent"]) / name), "tree_revision": saved.get("tree_revision")}
                       for name, saved in active.items() if name not in self.loader.skills],
                "archives": [saved["folder"] for key, saved in archived.items()
                             if key not in state["archives"] and saved["folder"] not in state["leftovers"]],
                "usage": usage_before}
            try:
                self._save(state)
                if passes is not None:
                    for current in out:
                        source = Path(current["path"])
                        hold = stage / "superseded-skills" / current["name"]
                        hold.parent.mkdir(parents=True, exist_ok=True)
                        _move_tree(source, hold)
                        displaced_active.append((hold, source, self._usage(current["name"])))
                        self.loader.skills.pop(current["name"], None)
                for archive_id, old in list(state["archives"].items()):
                    # A copy of one skill replaces the archive of those same bytes, never an older one.
                    if archive_id in archived or archive_id in beside_archives or (record.get("scope") != "managed_slice" and
                                                  not (record.get("scope") == "named" and old.get("tree_revision") ==
                                                       active.get(old["name"], {}).get("tree_revision"))):
                        continue
                    # Off the list now, deleted once everything is in its place: a restore that
                    # dies half way still finds every archive.
                    displaced.append((archive_id, old))
                    state["archives"].pop(archive_id)
                for name, saved in active.items():
                    destination = Path(saved["parent"]) / name
                    if name in self.loader.skills:
                        continue  # exact fingerprint was verified above
                    source = stage / "skills" / name
                    if not _holds(source, saved.get("tree_revision")):
                        raise ValueError("backup_corrupt")
                    if not self._place_free(destination, _files_of(source) if destination.exists() else {}):
                        cleared.append((self._clear(destination), destination))
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    _move_tree(source, destination)
                    placed.append(destination)
                    state["clocks"][name] = _now()  # its idle clock starts again
                    self._approve_again({"place": destination, "tree_revision": saved["tree_revision"],
                                         "approved": saved.get("approved") or any(
                                             old.get("approved") and old["name"] == name
                                             and old.get("tree_revision") == saved["tree_revision"]
                                             for _id, old in displaced)})
                for name, saved in active.items():
                    prior = saved.get("usage") or {}
                    current = self._usage(name)
                    if current is None and prior:
                        raise ValueError("usage_unreadable")
                    if current is not None:
                        self.usage.reconcile_controls(
                            name, state=prior.get("state", STATE_ACTIVE),
                            pinned=bool(prior.get("pinned")),
                            expected_origin=prior.get("origin"),
                        )
                for archive_id, saved in archived.items():
                    if archive_id in state["archives"]:
                        continue
                    source = stage / "archives" / archive_id
                    destination = self.archive_dir / saved["folder"]
                    if not source.is_dir() or _tree_revision(source) != saved.get("tree_revision"):
                        raise ValueError("backup_corrupt")
                    self.archive_dir.mkdir(parents=True, exist_ok=True)
                    if saved["folder"] in state["leftovers"]:
                        state["leftovers"].remove(saved["folder"])  # still there, and whole: it is the archive again
                    else:
                        _move_tree(source, destination)
                        placed.append(destination)
                    state["archives"][archive_id] = {**saved, "identity": _identity(destination)}
                    restored_archive_ids.append(archive_id)
                    # Another skill may have the name by now; its row is not the archive's.
                    if not self._installed(saved["name"]) and self._usage(saved["name"]) is not None:
                        self.usage.reconcile_controls(saved["name"], state=STATE_ARCHIVED,
                                                      expected_origin=saved.get("origin"))
                if record.get("scope") == "managed_slice":
                    for key in ("paused", "adopted", "last_run", "last_report", "run_count"):
                        state[key] = record["state_snapshot"][key]
                self._rediscover()
                if any(name not in self.loader.skills for name in active):
                    raise ValueError("restore_not_loaded")
                done = {**({"passes": passes} if passes is not None else {}), "backup_id": safety_id,
                        "removed_archives": [archive_id for archive_id, _old in displaced],
                        "restored_identity": {name: _identity(Path(saved["parent"]) / name)
                                              for name, saved in active.items()},
                        "archive_ids": restored_archive_ids,
                        "after": [record["digest"]]}
                # Every folder is in its place, and what goes now is in the safety copy: from here
                # on a hub that dies has done it.
                state["leftovers"] += [old["folder"] for _id, old in displaced]
                state["unfinished"] = {"ledger_id": journal_id, "stage": stage.name, "done": done}
                self._save(state)
                folder.cleanup()
            except Exception as exc:
                logger.warning("the backup could not be restored; putting the library back", exc_info=True)
                # First what was taken out (only the stage and the safety copy have it).
                state["unfinished"] = note
                state["archives"].update(displaced)
                stuck = []
                for hold, destination, prior_usage in reversed(displaced_active):
                    if hold.exists():
                        try:
                            _move_tree(hold, destination)
                        except (OSError, ValueError):
                            stuck.append(destination.name)
                            continue
                        if prior_usage is not None:
                            self.usage.reconcile_controls(
                                destination.name, state=prior_usage.get("state", STATE_ACTIVE),
                                pinned=bool(prior_usage.get("pinned")),
                                expected_origin=prior_usage.get("origin"),
                            )
                stuck += self._take_back([(path, path, True) for path in placed], cleared)
                state["leftovers"] = leftovers
                for name in active:
                    if usage_before[name] is None:
                        self.usage.restore_record(name, None)
                for name, prior_row in usage_before.items():
                    if prior_row is not None:
                        self.usage.reconcile_controls(name, state=prior_row.get("state", STATE_ACTIVE),
                                                      pinned=bool(prior_row.get("pinned")))
                for path in placed:
                    if not path.exists():
                        self.loader.skills.pop(path.name, None)
                for archive_id in restored_archive_ids:
                    state["archives"].pop(archive_id, None)
                state |= controls
                self._rediscover()
                if stuck:
                    raise RuntimeError(f"still in their places: {', '.join(stuck)}") from exc
                state["unfinished"] = None
                raise _NothingChanged(_refusal(exc)) from exc
        for aside, _place in cleared:
            shutil.rmtree(aside, ignore_errors=True)
        for _archive_id, old in displaced:
            if _discard(self.archive_dir / old["folder"]):
                state["leftovers"].remove(old["folder"])
        if passes is not None:
            self._mark_passes(passes, journal_id)
        return done

    @contextlib.contextmanager
    def _stage(self, state: dict):
        """A private folder for one restore. It stays while a skill the restore took out may be in it."""
        folder = tempfile.TemporaryDirectory(prefix="curator-rollback-", dir=self.state_dir,
                                             ignore_cleanup_errors=True, delete=False)
        try:
            yield folder
        finally:
            if not state["unfinished"]:
                folder.cleanup()


__all__ = ["CuratorOperations", "READ_VIEWS", "MUTATIONS"]
