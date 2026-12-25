"""mutation_ledger.py — one reversible record of every change to an installed skill (H346).

What this hub does to a skill folder (a generated skill, an owner's or an agent's batch, an
approved proposal, an import, update or catalog repair, a marketplace install or uninstall, an
approval, a discard, the curator) runs inside :func:`mutation` or
:meth:`~SkillMutationLedger.tree_pass`, and its file tools, which work on any path, inside
:func:`file_changes`. The ledger keeps the folder as it was before and after, so any one change
can be undone and the undo is itself such a change. It is always on: there is no setting that
turns it off.

Under ``<data root>/skill_ledger``::

    entries.jsonl       append-only; each line carries the sha256 of the line before it
    objects/ab/<sha>    file bytes and folder manifests, named by their sha256, mode 0600

A manifest lists every file (sha256, mode, size), link (its target, never followed) and
directory of a folder, control markers included. The bytes before a change are stored and
the entry is written *before* the change runs; when that is not possible the change is
refused (:class:`SkillLedgerError`), so nothing is ever changed that cannot be put back.

Every line also leaves its digest in the hub's audit log, in the file's order. The history
compares the two, so a last line that was edited, a cut end and a removed file show as well
(the chain inside the file only covers a line that another one follows), and so does a line
somebody added, wherever it stands. A line that contradicts an earlier one (an id used twice,
a second end) is not followed at all. Only a first line whose own digest is in the audit log
may stand for older ones that were dropped.

A change made by another program (an editor, a terminal command or script, also one the hub ran
for the owner, a skill's own code, an update of Nerva itself) is not seen as it happens. The next recorded change or
snapshot of that skill finds the folder different from what the ledger last saw and records
the difference as ``external_change``; a skill the ledger never saw before has nothing to differ
from. A skill folder that is a link is never recorded: its files are somewhere else.

Adapted in idea from hermes-agent's skill ledger and curator backup (Nous Research, MIT; see
LICENSES/hermes-agent-MIT.txt); the storage and the restore are Nerva's own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from agents.core.extensions.store_lock import StoreLockError, locked_store
from agents.core.paths import data_path

from .signing import SkillSourceSnapshot, _is_link_like, source_snapshot, verify_skill
from .usage import STATE_ACTIVE, STATE_ARCHIVED

logger = logging.getLogger("jarvis.skills.ledger")

#: What one skill folder may hold and still be recorded. A larger one is refused by name.
MAX_FILES = 5_000
MAX_TREE_BYTES = 256 * 1024 * 1024
#: Retention: past either bound the oldest entries go, down to three quarters of it. The
#: newest entry of each skill, the newest one that placed it from its source and the newest
#: snapshot of each skills folder always stay.
MAX_ENTRIES = 2_000
MAX_STORE_BYTES = 1024 * 1024 * 1024
_STORE_CHECK_EVERY = 25
#: How long a writer waits for another change to the same skill in this process.
CLAIM_SECONDS = 10.0
#: The token of a folder that is not there (a restore must name what it replaces).
ABSENT = "absent"
#: Folders beside the skills of a named profile, whose skills folder is the hub's own
#: ``<data root>/skills``: what the hub set aside there is no skill.
_SET_ASIDE = frozenset({"archive", "batch-archive", "catalog-repair-backups", "discarded", "procedure-requests"})
#: Staging a restore uses the prefix the marketplace sweeps, so an abandoned one is removed.
_STAGING_PREFIX = ".nerva-install-restore-"
_PENDING = "PENDING_REVIEW"
#: The operations that write skill text, recorded as the kernel kind they belong to; every
#: other one (an install, a removal, a restore) is a ``skill.install``.
_GENERATION = frozenset({"generate", "create", "patch", "approve"})
#: The operations that place a skill from its source: what each skill's lock is read from
#: (``source_lock``), so retention keeps the newest one of every skill.
PLACING = frozenset({"import", "reimport", "update", "install"})


class PerThread:
    """An attribute that says how a call ended ("why the last approval was refused"), with a
    value of its own in each thread: the changes run in worker threads, and a caller reads the
    outcome of its own call, never of one that ended meanwhile in another."""

    def __init__(self, default: Callable[[], Any]) -> None:
        self._default = default

    def __set_name__(self, _owner: type, name: str) -> None:
        self._slot = f"_{name}_by_thread"

    def __get__(self, holder: Any, _owner: type | None = None) -> Any:
        if holder is None:
            return self._default()
        own = holder.__dict__.setdefault(self._slot, threading.local())
        if not hasattr(own, "value"):
            own.value = self._default()
        return own.value

    def __set__(self, holder: Any, value: Any) -> None:
        holder.__dict__.setdefault(self._slot, threading.local()).value = value


class SkillLedgerError(OSError):
    """A skill could not be recorded, so it was not changed; ``reason`` is a fixed word."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


class _Record:
    """One open mutation, as the writer inside it sees it."""

    def __init__(self, entry_id: str = "", before: dict | None = None) -> None:
        self.id = entry_id
        self.before = before
        self.open = True


_ACTIVE: ContextVar[Mapping[str, _Record]] = ContextVar("nerva_skill_mutations", default=MappingProxyType({}))
_CLAIMS_GUARD = threading.Lock()
_CLAIMS: dict[str, threading.Lock] = {}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _tree_of(state: dict | None) -> str | None:
    return state.get("tree") if isinstance(state, dict) else None


def _safe_rel(rel: Any) -> bool:
    if not isinstance(rel, str) or not rel or "\x00" in rel or (os.name == "nt" and ("\\" in rel or ":" in rel)):
        return False
    path = PurePosixPath(rel)
    return not path.is_absolute() and ".." not in path.parts and path.as_posix() == rel


def _printable(name: Any) -> str:
    """A file or folder name as text an answer, a log row or a console can carry: POSIX allows
    names that are not UTF-8, and those bytes show as ``\\udcff``."""
    return str(name).encode("utf-8", "backslashreplace").decode("utf-8")


def tree_changes(old: dict | None, new: dict | None) -> list[dict]:
    """What turns the folder ``old`` into ``new``: ``[{path, change}]``, by path."""
    def flat(tree: dict | None) -> dict[str, tuple]:
        if not tree:
            return {}
        return {**{rel: ("file", row[0], row[1]) for rel, row in tree["files"].items()},
                **{rel: ("link", target, 0) for rel, target in tree["links"].items()}}

    was, now = flat(old), flat(new)
    out = []
    for rel in sorted(was.keys() | now.keys()):
        if rel not in was:
            change = "added"
        elif rel not in now:
            change = "removed"
        elif was[rel][:2] != now[rel][:2]:
            change = "changed"
        elif was[rel][2] != now[rel][2]:
            change = "mode"
        else:
            continue
        out.append({"path": rel, "change": change})
    return out


_OPEN = frozenset({"unfinished", "interrupted"})
_STATUSES = _OPEN | {"applied", "unchanged", "failed"}
_NOT_A_LINE = (ValueError, KeyError, TypeError, AttributeError, UnicodeError)
#: What the check of the record counts; ``doubt`` of a compacted line carries them on.
_COUNTS = ("broken", "unreadable", "missing", "unconfirmed")


def _folder_name(name: Any) -> bool:
    return _safe_rel(name) and "/" not in name and name != "."


def _is_state(state: Any) -> bool:
    return (isinstance(state, dict) and isinstance(state["tree"], str) and len(state["tree"]) == 64
            and isinstance(state["source"], str) and "vouched" in state)


def _entry(record: Any) -> dict:
    """``record`` as an entry, or ValueError: a line another program wrote must neither break
    every later reading nor name a folder outside the skills folder."""
    good = (all(isinstance(record[key], str) for key in ("id", "root", "operation", "actor"))
            and record["status"] in _STATUSES)
    if record["type"] == "snapshot":
        good = (good and all(_folder_name(folder) and _is_state(state) for folder, state in record["trees"].items())
                and isinstance(record["skipped"], dict) and all(_folder_name(folder) for folder in record["skipped"]))
    else:
        good = (good and record["type"] == "mutation" and _folder_name(record["folder"])
                and all(state is None or _is_state(state) for state in (record["before"], record["after"])))
    if not good:
        raise ValueError("not a ledger entry")
    return {k: v for k, v in record.items() if k != "prev"}


class _Log:
    """The entries file, read once and appended to while its lock is held. ``lines`` reads
    those instead of the file."""

    def __init__(self, path: Path, lines: list[bytes] | None = None) -> None:
        self.path = path
        raw = b""
        if lines is None:
            with contextlib.suppress(FileNotFoundError):
                raw = path.read_bytes()
            lines = raw.split(b"\n") if raw else []
            if lines and not lines[-1]:
                lines.pop()
        self.torn = bool(raw) and not raw.endswith(b"\n")
        self.lines = lines
        self.digests = [_sha(line) for line in lines]
        self.unreadable = 0
        self.doubt: dict[str, int] = {}
        self.head: str | None = None            # the first line stands for dropped ones, up to this digest
        self.entries: dict[str, dict] = {}
        #: The lines each entry is told by, as their index.
        self.lines_of: dict[str, list[int]] = {}
        self.state: dict[tuple[str, str], dict | None] = {}
        #: Which line said so, and whether that line carries it from one that was not confirmed.
        self.told: dict[tuple[str, str], tuple[int, bool]] = {}
        self.unfinished: dict[tuple[str, str], str] = {}
        self.written: list[tuple[dict, str]] = []
        self._confirmed: set[str] | None = None
        for index in range(len(lines)):
            self._follow(index)

    def _follow(self, index: int) -> None:
        try:
            self._fold(json.loads(self.lines[index]), index)
        except _NOT_A_LINE:
            self.unreadable += 1

    def _fold(self, record: dict, index: int) -> None:
        """Take one line in. One that contradicts an earlier line raises and changes nothing:
        Nerva writes an id once and one end for it (two when another process took the writer
        for dead), so anything else was added from outside."""
        kind = record["type"]
        if kind == "compacted":
            if index:
                raise ValueError("only the first line carries entries")
            carried = [_entry(entry) for entry in record["carried"]]
            self.doubt = {key: max(0, int(record.get("doubt", {}).get(key, 0))) for key in _COUNTS}
            self.head = str(record["head"])
            for entry in carried:
                self._keep(entry, index)
        elif kind == "end":
            entry = self.entries.get(record["id"])
            if entry is None:
                return                                  # the end of an entry dropped since
            after = record["after"]
            if (entry["status"] not in _OPEN or record["status"] not in _STATUSES - {"unfinished"}
                    or not (after is None or _is_state(after))):
                raise ValueError("not the end of an open entry")
            self._keep({**entry, "status": record["status"], "after": after, "ended_at": record["at"],
                        "skill": entry.get("skill") or record.get("skill") or ""}, index)
        else:
            entry = _entry(record)
            if entry["id"] in self.entries:
                raise ValueError("an id is used once")
            self._keep(entry, index)

    def _keep(self, entry: dict, index: int) -> None:
        self.entries[entry["id"]] = entry
        self.lines_of.setdefault(entry["id"], []).append(index)
        told = (index, index == 0 and self.head is not None and bool(entry.get("unconfirmed")))
        if entry["type"] == "snapshot":
            for key in [k for k in self.state if k[0] == entry["root"]
                        and k[1] not in entry["trees"] and k[1] not in entry["skipped"]]:
                self.state[key], self.told[key] = None, told
            for folder, state in entry["trees"].items():
                self.state[(entry["root"], folder)], self.told[(entry["root"], folder)] = state, told
            return
        key = (entry["root"], entry["folder"])
        if entry["status"] == "unfinished":
            self.unfinished[key] = entry["id"]
        else:
            self.state[key], self.told[key] = entry["after"], told
            if self.unfinished.get(key) == entry["id"]:
                del self.unfinished[key]

    def confirmed(self) -> set[str]:
        """The digests the audit log has, as of the first call while the file is held, and those
        of the lines written since."""
        if self._confirmed is None:
            self._confirmed = {row[1] for row in _audited() or ()}
        return self._confirmed | {digest for _entry, digest in self.written}

    @property
    def tip(self) -> str:
        """What the line after the last one names as the line before it."""
        if self.head is not None and len(self.lines) == 1:
            return self.head
        return self.digests[-1] if self.digests else ""

    def append(self, record: dict) -> None:
        line = _canonical({**record, "prev": self.tip})
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(self.path, flags, 0o600), "ab") as handle:
            handle.write((b"\n" if self.torn else b"") + line + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.torn = False
        self.lines.append(line)
        self.digests.append(_sha(line))
        self._follow(len(self.lines) - 1)
        # An end can outlive its entry (the hub's data was erased meanwhile).
        known = self.entries.get(record["id"], {"operation": "unknown", "actor": "unknown"})
        self.written.append(({**known, **record}, self.digests[-1]))

    def witness(self) -> bool:
        """Put the digest of each line written since the last call in the audit log, while the
        file is still held, so the two keep one order. Whether there was any."""
        written, self.written = self.written, []
        for entry, digest in written:
            _audit(entry, digest)
        return bool(written)


class SkillMutationLedger:
    """The ledger under one data root. Cheap to construct: nothing is read until used."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / "entries.jsonl"
        self.objects = self.root / "objects"

    # ── bytes ────────────────────────────────────────────────────────────────────────

    def _object(self, sha: str) -> Path:
        return self.objects / sha[:2] / sha

    def _put(self, data: bytes) -> str:
        sha = _sha(data)
        target = self._object(sha)
        with contextlib.suppress(FileNotFoundError):
            if not target.is_symlink() and _sha(target.read_bytes()) == sha:
                return sha
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")       # created 0600
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return sha

    def _get(self, sha: str) -> bytes:
        try:
            data = self._object(sha).read_bytes()
        except OSError as exc:
            raise SkillLedgerError("bytes_missing", "bytes this entry needs are no longer stored") from exc
        if _sha(data) != sha:
            raise SkillLedgerError("bytes_damaged", "stored bytes do not match their digest")
        return data

    def _tree(self, tree_id: str | None) -> dict | None:
        return None if tree_id is None else json.loads(self._get(tree_id))

    @staticmethod
    def _read(path: Path) -> tuple[bytes, int]:
        """One regular file's bytes and mode; refused when it keeps changing under the read."""
        flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        for _attempt in range(3):
            with os.fdopen(os.open(path, flags), "rb") as handle:
                before = os.fstat(handle.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise SkillLedgerError("special_file", "the skill folder holds a file that is not a plain file")
                if before.st_size > MAX_TREE_BYTES:
                    raise SkillLedgerError("too_large", "the skill folder is too large to record")
                data = handle.read()
                after = os.fstat(handle.fileno())
            if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns) and len(data) == after.st_size:
                return data, stat.S_IMODE(after.st_mode) & 0o777
        raise SkillLedgerError("changing", "a file of the skill kept changing while it was read")

    def _scan(self, folder: Path, *, store: bool) -> tuple[str | None, dict | None]:
        """The folder as ``(manifest id, manifest)``; ``(None, None)`` when it is not there.
        With ``store`` every byte of it is kept first."""
        keep = self._put if store else _sha
        try:
            if not os.path.lexists(folder):
                return None, None
            if _is_link_like(folder) or not folder.is_dir():
                raise SkillLedgerError("linked_folder", "the skill's folder is a link or not a folder")
            files: dict[str, list] = {}
            links: dict[str, str] = {}
            dirs: dict[str, int] = {}
            total = 0
            pending = [(folder, "")]
            while pending:
                here, prefix = pending.pop()
                dirs[prefix or "."] = stat.S_IMODE(here.stat().st_mode) & 0o777
                with os.scandir(here) as listing:
                    children = sorted(listing, key=lambda item: item.name)
                for child in children:
                    path = Path(child.path)
                    rel = f"{prefix}/{child.name}" if prefix else child.name
                    if _is_link_like(path):
                        links[rel] = os.readlink(path)
                    elif child.is_dir(follow_symlinks=False):
                        pending.append((path, rel))
                    elif child.is_file(follow_symlinks=False):
                        data, mode = self._read(path)
                        total += len(data)
                        if total > MAX_TREE_BYTES:
                            raise SkillLedgerError("too_large", "the skill folder is too large to record")
                        files[rel] = [keep(data), mode, len(data)]
                    else:
                        raise SkillLedgerError("special_file",
                                               "the skill folder holds a file that is not a plain file")
                    if len(files) + len(links) + len(pending) + len(dirs) > MAX_FILES:
                        raise SkillLedgerError("too_large", "the skill folder holds too many files to record")
            tree = {"files": files, "links": links, "dirs": dirs}
            return keep(_canonical(tree)), tree
        except SkillLedgerError:
            raise
        except (OSError, UnicodeError) as exc:
            raise SkillLedgerError("unavailable", "the skill's bytes could not be recorded") from exc

    @staticmethod
    def _standing(folder: Path, approvals: Any) -> tuple[bool, str]:
        """Whether the owner vouches for the bytes now, and their source fingerprint. A doubt
        reads as vouched: a restore of those bytes then asks for review again."""
        try:
            source = source_snapshot(folder)
        except (OSError, UnicodeError):             # a link, or a file name that is not UTF-8
            return True, ""
        try:
            if approvals.approved_snapshot(folder, snapshot=source) is not None:
                return True, source.fingerprint
            return verify_skill(folder, snapshot=source) == (True, "signed"), source.fingerprint
        except Exception:
            logger.warning("the standing of a skill could not be read", exc_info=True)
            return True, source.fingerprint

    def _capture(self, folder: Path, approvals: Any) -> dict | None:
        tree_id, _tree = self._scan(folder, store=True)
        if tree_id is None:
            return None
        vouched, source = self._standing(folder, approvals)
        return {"tree": tree_id, "vouched": vouched, "source": source}

    # ── the log ──────────────────────────────────────────────────────────────────────

    @contextlib.contextmanager
    def _locked(self) -> Iterator[_Log]:
        """The log, held against every other thread and process. Never held while a writer's
        own code runs, so it can be taken under any of their locks."""
        try:
            if self.root.is_symlink() or self.path.is_symlink():
                raise SkillLedgerError("unavailable", "the skill ledger's folder is a link")
            with locked_store(self.path):
                log = _Log(self.path)
                try:
                    yield log
                finally:
                    grew = log.witness()
                if grew:
                    self._trim(log)
        except (SkillLedgerError, StoreLockError) as exc:
            if isinstance(exc, SkillLedgerError):
                raise
            raise SkillLedgerError("unavailable", "the skill ledger is not available") from exc
        except OSError as exc:
            raise SkillLedgerError("unavailable", "the skill ledger could not be written") from exc

    def _mutation_line(self, entry_id: str, key: tuple[str, str], operation: str, *, actor: str,
                       before: dict | None, after: dict | None, status: str, origin: str = "",
                       skill: str = "", group: str = "", restores: str = "") -> dict:
        return {"v": 1, "type": "mutation", "id": entry_id, "at": _now(), "operation": operation,
                "kind": "skill.generation" if operation in _GENERATION else "skill.install",
                "actor": actor, "origin": origin, "root": key[0], "folder": key[1], "skill": skill,
                "group": group, "restores": restores, "before": before, "after": after, "status": status}

    def _reconcile(self, log: _Log, key: tuple[str, str], current: dict | None, *,
                   operation: str = "external_change", actor: str = "unknown", group: str = "",
                   skill: str = "") -> None:
        """Bring the ledger up to what is on disk now: close an entry whose writer died, and
        record a change it did not see."""
        if key in log.unfinished:
            log.append({"v": 1, "type": "end", "id": log.unfinished[key], "at": _now(), "skill": skill,
                        "status": "interrupted", "after": current})
        elif key in log.state and _tree_of(log.state[key]) != _tree_of(current):
            line = self._mutation_line(uuid.uuid4().hex, key, operation, actor=actor, group=group, skill=skill,
                                       before=log.state[key], after=current, status="applied")
            # What the folder was comes from an earlier line: where the audit log does not confirm
            # that one, this entry must not vouch for it.
            index, doubted = log.told[key]
            if doubted or log.digests[index] not in log.confirmed():
                line["unconfirmed"] = True
            log.append(line)

    # ── recording ────────────────────────────────────────────────────────────────────

    @contextlib.contextmanager
    def mutation(self, folder: str | Path, operation: str, *, actor: str, origin: str = "", skill: str = "",
                 group: str = "", restores: str = "", approvals: Any = None) -> Iterator[_Record]:
        """Record what the body does to the skill folder ``folder`` as one entry.

        Raises :class:`SkillLedgerError` before the body runs when the folder's bytes cannot
        be kept. Inside another recorded change of the same folder it adds nothing: the outer
        entry covers it. A body that changes nothing leaves an ``unchanged`` entry, which no
        list shows."""
        folder, key = _where(folder)
        name = "\n".join(key)
        outer = _ACTIVE.get().get(name)
        if outer is not None and outer.open:
            yield outer
            return
        approvals = approvals if approvals is not None else _approvals()
        with _claim(name):
            with self._locked() as log:
                before = self._capture(folder, approvals)
                skill = skill or _name_of(folder)
                self._reconcile(log, key, before, skill=skill)
                record = _Record(uuid.uuid4().hex, before)
                log.append(self._mutation_line(record.id, key, operation, actor=actor, origin=origin, skill=skill,
                                               group=group, restores=restores, before=before, after=None,
                                               status="unfinished"))
            reset = _ACTIVE.set({**_ACTIVE.get(), name: record})
            status = "applied"
            try:
                yield record
            except BaseException:
                status = "failed"
                raise
            finally:
                record.open = False
                with contextlib.suppress(ValueError):   # closed from another context: "open" says it all
                    _ACTIVE.reset(reset)
                self._end(record, folder, skill, status, approvals)

    def _end(self, record: _Record, folder: Path, skill: str, status: str, approvals: Any) -> None:
        # The change has happened: a failure here is logged, never raised over the writer's own
        # outcome. The entry stays unfinished (its "before" is safe) and the next one closes it.
        try:
            with self._locked() as log:
                after = self._capture(folder, approvals)
                if _tree_of(after) == _tree_of(record.before):
                    status = "unchanged"
                log.append({"v": 1, "type": "end", "id": record.id, "at": _now(), "status": status, "after": after,
                            "skill": skill or _name_of(folder)})
        except Exception:
            logger.error("skill ledger: how entry %s ended could not be recorded", record.id, exc_info=True)

    def _reconcile_root(self, log: _Log, root: Path, approvals: Any, **how: str) -> tuple[dict, dict]:
        """Every skill folder of ``root`` as it is now (``trees``), and the ones that cannot
        be recorded (``skipped``: folder to reason), with every unseen change recorded."""
        trees: dict[str, dict] = {}
        skipped: dict[str, str] = {}
        try:
            names = sorted(p.name for p in root.iterdir() if p.is_dir() and _is_skill_name(root, p.name))
        except FileNotFoundError:
            names = []
        for name in names:
            try:
                state = self._capture(root / name, approvals)
            except SkillLedgerError as exc:
                skipped[name] = exc.reason
                continue
            if state is not None:
                trees[name] = state
        where = str(root)
        for name in sorted({*trees, *(k[1] for k in log.state if k[0] == where)} - set(skipped)):
            claim = _CLAIMS.get("\n".join((where, name)))
            if claim is None or not claim.locked():     # else a change to it is running, and records it
                self._reconcile(log, (where, name), trees.get(name), skill=_name_of(root / name), **how)
        return trees, skipped

    def snapshot(self, root: str | Path, operation: str, *, actor: str, group: str = "",
                 required: Iterable[str] = (), approvals: Any = None) -> str:
        """Record the whole skills folder ``root`` as one entry a restore can return to.
        A folder that cannot be recorded is named in ``skipped``; one in ``required`` (this
        pass is about to change it) refuses the snapshot instead."""
        root = Path(root).resolve()
        approvals = approvals if approvals is not None else _approvals()
        with self._locked() as log:
            trees, skipped = self._reconcile_root(log, root, approvals)
            stopped = sorted(set(required) & set(skipped))
            if stopped:
                raise SkillLedgerError(skipped[stopped[0]], f"the skill folder {stopped[0]!r} cannot be recorded")
            entry_id = uuid.uuid4().hex
            log.append({"v": 1, "type": "snapshot", "id": entry_id, "at": _now(), "operation": operation,
                        "actor": actor, "group": group, "root": str(root), "trees": trees, "skipped": skipped,
                        "status": "applied"})
        return entry_id

    @contextlib.contextmanager
    def tree_pass(self, folders: Iterable[str | Path], operation: str, *, actor: str,
                  approvals: Any = None) -> Iterator[str]:
        """For a body that moves several skill ``folders`` in or out (the curator): each skills
        folder they lie in is snapshotted first, each of them is an entry of its own, and so is
        any other skill found changed when the body is done."""
        approvals = approvals if approvals is not None else _approvals()
        group = uuid.uuid4().hex
        where = sorted({_where(folder)[1] for folder in folders})
        roots = [Path(root) for root in dict.fromkeys(root for root, _name in where)]
        for root in roots:
            self.snapshot(root, f"before_{operation}", actor=actor, group=group, approvals=approvals,
                          required=[name for at, name in where if at == str(root)])
        try:
            with contextlib.ExitStack() as record:
                for root, name in where:
                    record.enter_context(self.mutation(Path(root) / name, operation, actor=actor, group=group,
                                                       approvals=approvals))
                yield group
        finally:
            for root in roots:
                try:
                    with self._locked() as log:
                        self._reconcile_root(log, root, approvals, operation=operation, actor=actor, group=group)
                except Exception:
                    logger.error("skill ledger: a %s pass could not be recorded", operation, exc_info=True)

    # ── reading ──────────────────────────────────────────────────────────────────────

    def _snapshot_log(self) -> _Log:
        try:
            log = _Log(self.path)
            if log.torn:                    # perhaps another writer's line, half read
                time.sleep(0.05)
                log = _Log(self.path)
            return log
        except OSError as exc:
            raise SkillLedgerError("unavailable", "the skill ledger could not be read") from exc

    def verify(self, log: _Log | None = None, audited: list[tuple[str, str, int]] | None = None) -> dict:
        """Whether the file is what was written: every line carries the digest of the one
        before it (``broken``) and can be followed (``unreadable``: it cannot be read, or it
        contradicts an earlier line), and the audit log's digests, ``audited``, are all there
        (``missing``: lines written once and changed, cut or gone since). ``unconfirmed``
        counts every line the audit log has no row for, wherever it stands: it was added from
        outside, or its row could not be written or was dropped since. When the audit log
        could not be read (``audited`` None) that is every line. Each count goes on with what
        was found in lines that retention has dropped since.

        Which rows are older than the first line is read from that line's own audit row, never
        from the line: one without a row stands for nothing, and every row still counts."""
        log = log or self._snapshot_log()
        digests = log.digests
        previous, broken, compacted = "", 0, False
        for index, line in enumerate(log.lines):
            try:
                record = json.loads(line)
                if record.get("type") == "compacted" and index == 0:
                    previous, compacted = str(record["head"]), True
                    continue
                if record.get("prev") != previous:
                    broken += 1
            except _NOT_A_LINE:
                pass                                    # a torn line: counted in "unreadable"
            previous = digests[index]
        rows: list[str] = []
        cuts: dict[str, int] = {}                       # a compaction, and the first row it did not drop
        for what, digest, kept in audited or ():
            if what == "line":
                rows.append(digest)
            else:
                cuts[digest] = max(0, len(rows) - kept)
        present, start = set(digests), 0
        if compacted and cuts:
            # Nerva replaces the file only after the row is written, and the audit log's retention
            # removes the older rows first: with any such row there, one of them is this line's.
            broken += digests[0] not in cuts
            start = cuts.get(digests[0], list(cuts.values())[-1])
        known = cuts.keys() | set(rows)
        found = {"broken": broken, "unreadable": log.unreadable,
                 "missing": sum(digest not in present for digest in rows[start:]),
                 "unconfirmed": sum(digest not in known for digest in digests)}
        found = {key: count + log.doubt.get(key, 0) for key, count in found.items()}
        return {"ok": not (found["broken"] or found["missing"] or found["unreadable"]), "lines": len(log.lines),
                **found, "audit_read": audited is not None}

    def _checked_log(self) -> tuple[_Log, dict, list[tuple[str, str, int]] | None]:
        """The log, its check and what the audit log says. The audit log is read first, so a
        line written in between can only look unconfirmed; a writer caught between the two is
        waited for."""
        for attempt in range(4):
            audited = _audited()
            log = self._snapshot_log()
            chain = self.verify(log, audited)
            if audited is None or (chain["ok"] and (not log.digests or log.digests[-1] in {row[1] for row in audited})):
                break
            if attempt < 3:
                time.sleep(0.05)
        return log, chain, audited

    @staticmethod
    def _doubted(log: _Log, audited: list[tuple[str, str, int]] | None) -> dict[str, bool]:
        """The entries told by a line the audit log does not confirm, or that start from what one
        said, each with whether such a line may hide it: Nerva wrote its start, and its end came
        from who knows where."""
        known, out = {row[1] for row in audited or ()}, {}
        for entry_id, at in log.lines_of.items():
            sure = [log.digests[index] in known for index in at]
            if log.entries[entry_id].get("unconfirmed"):            # found when this line was written
                out[entry_id] = True
            elif not all(sure):
                out[entry_id] = sure[0]
        return out

    def _public(self, entry: dict, confirmed: bool) -> dict:
        out = {k: entry.get(k) for k in ("id", "at", "type", "operation", "kind", "actor", "origin", "status", "group",
                                         "restores")}
        out["confirmed"] = confirmed
        if entry["type"] == "snapshot":
            return {**out, "skills": len(entry["trees"]),
                    "skipped": {_printable(folder): why for folder, why in entry["skipped"].items()}}
        out.update(skill=_printable(entry.get("skill") or entry["folder"]), folder=_printable(entry["folder"]),
                   created=entry["before"] is None, removed=entry["after"] is None and entry["status"] != "unfinished")
        return out

    def history(self, skill: str | None = None, *, limit: int = 50) -> dict:
        """The newest entries first, optionally of one skill (its name or its folder)."""
        log, chain, audited = self._checked_log()
        doubted = self._doubted(log, audited)
        rows = [e for e in reversed(log.entries.values()) if (e["status"] != "unchanged" or doubted.get(e["id"]))
                and (skill is None or (e["type"] == "mutation"
                                       and skill in (_printable(e.get("skill")), _printable(e["folder"]))))]
        return {"entries": [self._public(e, e["id"] not in doubted) for e in rows[:max(1, int(limit))]],
                "total": len(rows), "chain": chain}

    def trail(self, root: str | Path) -> dict[str, list[tuple[dict, bool]]]:
        """Every recorded change to each skill folder of ``root``, oldest first, each with
        whether the audit log confirms all the lines that tell it."""
        log, _chain, audited = self._checked_log()
        doubted, where = self._doubted(log, audited), str(Path(root).resolve())
        out: dict[str, list[tuple[dict, bool]]] = {}
        for entry in log.entries.values():
            if entry["type"] == "mutation" and entry["root"] == where:
                out.setdefault(entry["folder"], []).append((entry, entry["id"] not in doubted))
        return out

    def recorded_file(self, state: dict | None, rel: str) -> bytes | None:
        """The bytes the file ``rel`` had in a recorded ``state`` of a folder; None without it."""
        row = (self._tree(_tree_of(state)) or {"files": {}})["files"].get(rel)
        return None if row is None else self._get(row[0])

    # ── restore ──────────────────────────────────────────────────────────────────────

    def _steps(self, entry: dict) -> tuple[list[dict], str]:
        """Each folder a restore of ``entry`` changes, from what it is now to what it was
        before, and the token of what is there now."""
        root = Path(entry["root"])
        if entry["type"] == "mutation":
            now, _tree = self._scan(root / entry["folder"], store=False)
            wanted = {entry["folder"]: entry["before"]}
            current = {entry["folder"]: now}
            token = now or ABSENT
        else:
            wanted = dict(entry["trees"])
            current = {}
            with contextlib.suppress(FileNotFoundError):
                for path in sorted(root.iterdir()):
                    if path.name.startswith(".") or not path.is_dir() or path.name in entry["skipped"]:
                        continue
                    if path.name in wanted or not _is_link_like(path):
                        current[path.name], _tree = self._scan(path, store=False)
            for folder in current:
                wanted.setdefault(folder, None)
            token = _sha(_canonical(current))
        steps = [{"folder": root / folder, "was": wanted[folder], "now": current.get(folder)}
                 for folder in sorted(wanted) if _tree_of(wanted[folder]) != current.get(folder)]
        return steps, token

    def preview(self, entry_id: str, *, loader: Any = None, roots: Iterable[Path] = ()) -> dict | None:
        """What restoring the state before ``entry_id`` would change, for the owner to read
        first; ``current`` is what the restore must be asked with. None for an unknown id."""
        log, _chain, audited = self._checked_log()
        entry = log.entries.get(entry_id)
        if entry is None:
            return None
        doubted = entry_id in self._doubted(log, audited)
        out = {"entry": self._public(entry, not doubted), "restorable": False, "reason": "", "current": "", "skills": [],
               "later_changes": 0}
        ids = list(log.entries)
        out["later_changes"] = sum(
            1 for other in ids[ids.index(entry_id) + 1:]
            if log.entries[other]["type"] == "mutation" and log.entries[other]["status"] != "unchanged"
            and log.entries[other]["root"] == entry["root"]
            and (entry["type"] == "snapshot" or log.entries[other]["folder"] == entry["folder"]))
        if entry["type"] == "mutation":
            try:
                out["entry"]["changes"] = _shown(tree_changes(self._tree(_tree_of(entry["before"])),
                                                              self._tree(_tree_of(entry["after"]))))
            except SkillLedgerError as exc:
                return {**out, "reason": exc.reason}
        try:
            steps, out["current"] = self._steps(entry)
            for step in steps:
                _now_id, now = self._scan(step["folder"], store=False)
                wanted = self._tree(_tree_of(step["was"]))
                for sha in {row[0] for row in (wanted or {"files": {}})["files"].values()}:
                    self._get(sha)
                out["skills"].append({"folder": _printable(step["folder"].name), "removes_skill": wanted is None,
                                      "needs_review": self._needs_review(step["was"], doubted),
                                      "changes": _shown(tree_changes(now, wanted))})
            reason = self._refusal(entry, steps, loader, roots)
        except SkillLedgerError as exc:
            reason = exc.reason
        return {**out, "restorable": not reason, "reason": reason}

    def _refusal(self, entry: dict, steps: list[dict], loader: Any, roots: Iterable[Path]) -> str:
        from . import loader as skill_loader

        root = Path(entry["root"])
        # The last one is where `nerva import apply` puts skills, whatever folder the hub loads.
        allowed = [*skill_loader.skill_roots(), skill_loader._writable_skills_dir(), *roots, data_path("skills")]
        if root not in {Path(r).resolve() for r in allowed}:
            return "root_changed"
        if not steps:
            return "already_restored"
        touched = {step["folder"] for step in steps}
        for step in steps:
            raw = (self._tree(_tree_of(step["was"])) or {"files": {}})["files"].get("SKILL.md")
            if raw is None:
                continue
            name = skill_loader.loader_name(step["folder"], self._get(raw[0]))
            if name and name == skill_loader.loader_name(step["folder"]):
                continue                                            # it holds that name already
            holder = skill_loader.name_holder(name, except_dir=step["folder"], extra_roots=[root],
                                              registry=getattr(loader, "skills", None))
            if holder is not None and _where(holder)[0] not in touched:
                return "name_taken"
        return ""

    @staticmethod
    def _needs_review(was: dict | None, doubted: bool) -> bool:
        """Whether the owner vouched for these bytes then, or (``doubted``) the audit log does
        not confirm that they ever were this skill's. A restore brings the bytes back,
        never the approval, not even one that still stands (the curator's archive leaves it
        until the hub's next start): the same undo asks for the same review every time."""
        return bool(was and (was["vouched"] or doubted))

    def restore(self, entry_id: str, *, expected_current: str, loader: Any = None, roots: Iterable[Path] = (),
                gate: Callable[[dict], Any] | None = None, actor: str = "owner") -> dict:
        """Put back what was there before ``entry_id``: one skill, or for a snapshot the whole
        skills folder. ``expected_current`` is the token :meth:`preview` answered, so nothing
        the owner did not see is replaced. The restore is recorded like any other change (a
        whole-folder one is snapshotted first), so it can be undone the same way. All or
        nothing: a skill that cannot be put back returns the earlier ones to what they were."""
        log, _chain, audited = self._checked_log()
        entry = log.entries.get(entry_id)
        if entry is None:
            return {"ok": False, "reason": "unknown_entry"}
        doubted = entry_id in self._doubted(log, audited)
        approvals = getattr(loader, "_approval_store", None) or _approvals()
        try:
            steps, token = self._steps(entry)
            if token != expected_current:
                return {"ok": False, "reason": "changed_since_review"}
            reason = self._refusal(entry, steps, loader, roots)
        except SkillLedgerError as exc:
            reason = exc.reason
        if reason:
            return {"ok": False, "reason": reason}
        from agents.core.acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate

        refused = cross_skill_gate(
            gate or hub_skill_kernel_gate("skill.install", title="Undo a skill change"),
            {"kind": "skill.install", "action": "restore", "operation": "ledger_restore", "entry": entry_id,
             "skills": [_printable(step["folder"].name) for step in steps], "requested_by": actor, "risk_tier": 3,
             "reversible": True, "approval_mode": "owner"})
        if refused:
            return {"ok": False, "reason": refused}
        group = uuid.uuid4().hex
        done: list[dict] = []
        entries: list[str] = []
        try:
            if entry["type"] == "snapshot":
                self.snapshot(entry["root"], "before_restore", actor=actor, group=group, approvals=approvals,
                              required=[step["folder"].name for step in steps])
            for step in steps:
                step["review"] = self._needs_review(step["was"], doubted)
                with self.mutation(step["folder"], "restore", actor=actor, group=group, restores=entry_id,
                                   approvals=approvals) as record:
                    if _tree_of(record.before) != step["now"]:
                        raise SkillLedgerError("changed_since_review")
                    step["replaced"] = record.before
                    self._swap(step["folder"], _tree_of(step["was"]), review=step["review"], entry_id=entry_id)
                    done.append(step)
                entries.append(record.id)
        except Exception as exc:
            logger.warning("skill ledger: restore of %s stopped", entry_id, exc_info=True)
            stuck = []
            for step in reversed(done):
                try:
                    with self.mutation(step["folder"], "restore_undone", actor=actor, group=group,
                                       approvals=approvals):
                        self._swap(step["folder"], step["now"], review=False, entry_id=entry_id)
                except Exception:
                    logger.error("skill ledger: %s could not be returned", step["folder"].name, exc_info=True)
                    stuck.append(_printable(step["folder"].name))
            return {"ok": False, "reason": getattr(exc, "reason", "") or "restore_failed",
                    **({"not_returned": stuck} if stuck else {})}
        self._settle(steps, loader, approvals)
        live = set(_loaded_folders(loader).values())
        return {"ok": True, "entry_ids": entries, "group": group,
                "skills": [{"folder": _printable(step["folder"].name), "removed": step["was"] is None,
                            "needs_review": step["review"], "loaded": step["folder"] in live} for step in steps]}

    def _swap(self, folder: Path, tree_id: str | None, *, review: bool, entry_id: str) -> None:
        """Make ``folder`` exactly the stored ``tree_id`` (None: gone). It is built and checked
        beside the live one, which moves aside first and returns if the last rename fails."""
        folder.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=folder.parent))
        old, new = stage / "old", stage / "new"
        kept = False
        try:
            if tree_id is not None:
                self._write_tree(self._tree(tree_id) or {}, new)
                if review and not (new / _PENDING).exists():
                    (new / _PENDING).write_text(f"restored_from_skill_ledger={entry_id}\n", encoding="utf-8")
            if os.path.lexists(folder):
                os.rename(folder, old)
            if tree_id is not None:
                try:
                    os.rename(new, folder)
                except BaseException:
                    if old.exists():
                        kept = True
                        os.rename(old, folder)
                        kept = False
                    raise
        finally:
            if not kept:
                shutil.rmtree(stage, ignore_errors=True)

    def _write_tree(self, tree: dict, dest: Path) -> None:
        if not all(_safe_rel(rel) for part in ("files", "links", "dirs") for rel in tree[part] if rel != "."):
            raise SkillLedgerError("bytes_damaged", "a stored manifest names a path outside the skill")
        dest.mkdir()
        for rel in sorted(tree["dirs"]):
            (dest / rel).mkdir(exist_ok=True)
        for rel, (sha, mode, _size) in tree["files"].items():
            (dest / rel).write_bytes(self._get(sha))
            os.chmod(dest / rel, mode)
        for rel, target in tree["links"].items():               # last: nothing is written through one
            os.symlink(target, dest / rel)
        for rel in sorted(tree["dirs"], reverse=True):
            os.chmod(dest / rel, tree["dirs"][rel] | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)
        _id, built = self._scan(dest, store=False)
        if any(row["change"] != "mode" for row in tree_changes(tree, built)):
            raise SkillLedgerError("bytes_damaged", "the restored folder did not match its manifest")

    @staticmethod
    def _settle(steps: list[dict], loader: Any, approvals: Any) -> None:
        """The records beside the folders follow them: an approval of the folder goes (one for
        other bytes than these stays, it marks the folder as outside code), a removed skill
        leaves the registry and its usage row waits for its bytes."""
        skills, usage = getattr(loader, "skills", None), getattr(loader, "_usage", None)
        for step in steps:
            was, folder = step["was"], step["folder"]
            try:
                same = was is not None and approvals.approved_snapshot(
                    folder, snapshot=SkillSourceSnapshot((), was["source"])) is not None
                if was is None or step["review"] or same:
                    approvals.revoke(folder)
            except Exception:
                logger.warning("skill ledger: the approval of %s could not be settled", folder.name, exc_info=True)
            for name in [n for n, path in _loaded_folders(loader).items() if path == folder]:
                del skills[name]
                retire = getattr(usage, "retire", None)
                if was is None and callable(retire):
                    try:
                        retire(name, (step.get("replaced") or {}).get("source") or "")
                    except Exception:
                        logger.warning("skill ledger: the usage row of %s could not be retired", name, exc_info=True)
        if callable(getattr(loader, "discover", None)):
            try:
                loader.discover()
            except Exception:
                logger.warning("skill ledger: the skills could not be loaded again after a restore", exc_info=True)
        back = {step["folder"] for step in steps if step["was"] is not None}
        for name in [n for n, path in _loaded_folders(loader).items() if path in back] if usage is not None else ():
            try:
                if (usage.get(name) or {}).get("state") == STATE_ARCHIVED:
                    usage.set_state(name, STATE_ACTIVE)         # it is installed again
            except Exception:
                logger.warning("skill ledger: the usage row of %s could not be reopened", name, exc_info=True)

    # ── retention ────────────────────────────────────────────────────────────────────

    def _reachable(self, entries: Iterable[dict]) -> set[str]:
        out: set[str] = set()
        for entry in entries:
            states = entry["trees"].values() if entry["type"] == "snapshot" else (entry["before"], entry["after"])
            for tree_id in {_tree_of(state) for state in states} - {None} - out:
                out.add(tree_id)
                with contextlib.suppress(SkillLedgerError):
                    out.update(row[0] for row in self._tree(tree_id)["files"].values())
        return out

    def _trim(self, log: _Log) -> None:
        """Drop the oldest entries past the bounds, then the bytes nothing refers to."""
        over = len(log.entries) > MAX_ENTRIES
        if not over and len(log.lines) % _STORE_CHECK_EVERY:
            return
        try:
            sizes = {p.name: p.stat().st_size for p in self.objects.glob("*/*") if p.is_file()}
            if not over and sum(sizes.values()) <= MAX_STORE_BYTES:
                return
            order = list(log.entries.values())
            newest = {(e["root"], e.get("folder")): e["id"] for e in order}
            placed = {(e["root"], e["folder"]): e["id"] for e in order
                      if e["type"] == "mutation" and e["operation"] in PLACING and e["status"] == "applied"}
            must = {*newest.values(), *placed.values(), *log.unfinished.values()}
            keep_from = max(0, len(order) - MAX_ENTRIES * 3 // 4) if over else 0
            while True:
                kept = [e for i, e in enumerate(order) if i >= keep_from or e["id"] in must]
                live = self._reachable(kept)
                if (sum(size for sha, size in sizes.items() if sha in live) <= MAX_STORE_BYTES * 3 // 4
                        or keep_from >= len(order)):
                    break
                keep_from += max(1, (len(order) - keep_from) // 4)
            if not self._rewrite(log, {e["id"] for e in order[keep_from:]}, must):
                return
            for sha in sizes.keys() - live:
                self._object(sha).unlink(missing_ok=True)
        except (OSError, ValueError, KeyError):
            logger.warning("skill ledger: old entries could not be dropped", exc_info=True)

    def _rewrite(self, log: _Log, recent: set[str], must: set[str]) -> bool:
        """Replace the dropped front of the file by one line that carries the entries kept from
        it and the digest the next line expects, so the rest of the chain still verifies. The
        line also carries what was wrong with the front (``doubt``), so that dropping it, or
        enough added lines to have it dropped, clears nothing. False when the audit log cannot
        be read or told: nothing is dropped then."""
        cut = min((at[0] for entry_id, at in log.lines_of.items() if entry_id in recent and at[0] >= (log.head is not None)),
                  default=len(log.lines))
        if cut == 0:
            return True
        audited = _audited()
        if audited is None:
            return False
        front = _Log(self.path, log.lines[:cut])        # as it stood there: a later line may still end an entry
        doubted = self._doubted(front, audited)
        kept = [{**entry, **({"unconfirmed": True} if entry["id"] in doubted else {})}
                for entry in front.entries.values() if entry["id"] in recent | must]

        def head(doubt: dict) -> bytes:
            return _canonical({"v": 1, "type": "compacted", "at": now, "dropped": len(front.entries) - len(kept),
                               "carried": kept, "head": front.tip, "doubt": doubt})

        now, tail = _now(), log.lines[cut:]
        plain = head({})
        # The rows of the lines that stay: they follow each other in both, from the first one there.
        rows, stay = [row[1] for row in audited if row[0] == "line"], set(log.digests[cut:])
        after = next((len(rows) - i for i, digest in enumerate(rows) if digest in stay), 0)
        was = self.verify(log, audited)
        rest = self.verify(_Log(self.path, [plain, *tail]), [*audited, ("compacted", _sha(plain), after)])
        first = head({key: was[key] - rest[key] for key in _COUNTS if was[key] > rest[key]})
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(b"\n".join([first, *tail]) + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            if not _witness(f"{_COMPACTED}{after}", _sha(first), "old skill changes dropped"):
                return False
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return True


# ── the ledger of this hub ───────────────────────────────────────────────────────────

def ledger() -> SkillMutationLedger:
    """The ledger under the data root in force now."""
    return SkillMutationLedger(data_path("skill_ledger"))


def mutation(folder: str | Path, operation: str, *, actor: str, **how: Any):
    """:meth:`SkillMutationLedger.mutation` on this hub's ledger."""
    return ledger().mutation(folder, operation, actor=actor, **how)


def _is_skill_name(root: Path, name: str) -> bool:
    """Whether the folder ``name`` in the skills folder ``root`` can be a skill's."""
    return not name.startswith(".") and not (name in _SET_ASIDE and root == data_path("skills").resolve())


def skill_folder_of(path: str | Path) -> Path | None:
    """The skill folder the file ``path`` (resolved, there or not) lies in, or None: the first
    folder below a skills folder that the hub loads from or an import writes to."""
    from . import loader as skill_loader

    path = Path(path)
    try:
        roots = {Path(root).resolve() for root in (*skill_loader.skill_roots(), skill_loader._writable_skills_dir(),
                                                   data_path("skills"))}
    except (OSError, RuntimeError) as exc:              # a profile that cannot be used, a loop of links
        raise SkillLedgerError("unavailable", "the skills folders could not be read") from exc
    for root in sorted(roots, key=lambda item: len(item.parts), reverse=True):
        if path.is_relative_to(root):
            below = path.relative_to(root).parts
            return root / below[0] if len(below) > 1 and _is_skill_name(root, below[0]) else None
    return None


@contextlib.contextmanager
def file_changes(paths: Iterable[str | Path], operation: str, *, actor: str) -> Iterator[None]:
    """Record what the body does to the files ``paths`` as one entry for each skill they lie
    in; nothing at all for a file outside a skill. For writers that work on any path (the file
    tools and the undo of their changes). Raises :class:`SkillLedgerError` before the body."""
    folders = sorted({folder for folder in map(skill_folder_of, paths) if folder is not None})
    group = uuid.uuid4().hex if len(folders) > 1 else ""
    with contextlib.ExitStack() as record:
        for folder in folders:
            record.enter_context(mutation(folder, operation, actor=actor, group=group))
        yield


def _now() -> str:
    return datetime.fromtimestamp(time.time(), UTC).isoformat()


def _where(folder: str | Path) -> tuple[Path, tuple[str, str]]:
    folder = Path(folder)
    root = folder.parent.resolve()
    return root / folder.name, (str(root), folder.name)


@contextlib.contextmanager
def _claim(name: str) -> Iterator[None]:
    with _CLAIMS_GUARD:
        lock = _CLAIMS.setdefault(name, threading.Lock())
    if not lock.acquire(timeout=CLAIM_SECONDS):
        raise SkillLedgerError("busy", "another change to this skill is still running")
    try:
        yield
    finally:
        lock.release()


def _approvals() -> Any:
    from .approval import SkillApprovalStore

    return SkillApprovalStore()


def _loaded_folders(loader: Any) -> dict[str, Path]:
    """Each registered skill's name and its folder, resolved the way entries name theirs."""
    return {name: _where(skill.path)[0] for name, skill in list((getattr(loader, "skills", None) or {}).items())
            if getattr(skill, "path", None)}


def _name_of(folder: Path) -> str:
    """The name the skill registers under, or "" when there is none to read."""
    from .loader import loader_name

    return loader_name(folder) if (folder / "SKILL.md").is_file() else ""


def _shown(changes: list[dict]) -> list[dict]:
    return [{**row, "path": _printable(row["path"])} for row in changes]


def _audit(entry: dict, digest: str) -> None:
    """The audit row of one ledger line: what it says, and the digest that vouches for it."""
    _witness(f"{entry.get('kind') or 'skill.snapshot'}:{entry['operation']}:{entry['status']} "
             f"actor={entry['actor']} entry={entry['id']}", digest, f"skill {entry.get('folder') or 'folder snapshot'}")


def _witness(action: str, digest: str, about: str) -> bool:
    """One row in the hub's hash-chained audit log, and whether it was written. Without it the
    change stands and the history says the audit log does not confirm the line."""
    try:
        from agents.core.security.auth_audit import _resolve_sink
        from agents.core.security.types import SecurityEvent, SecurityEventType

        _resolve_sink().log(SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(), content_preview=_printable(about)[:200],
            action_taken=_printable(f"{action} line={digest}")))
        return True
    except Exception:
        logger.warning("skill ledger: %s has no audit row", action.split(" ", 1)[0], exc_info=True)
        return False


_ERASED = "skill.ledger:erased"
#: Followed by how many of the rows before it belong to lines that stayed in the file.
_COMPACTED = "skill.ledger:compacted kept="


def note_erased() -> None:
    """The owner erased the hub's data, this ledger with it: the lines before now are gone on
    purpose, so the history does not report them as missing."""
    _witness(_ERASED, _sha(b""), "the record of skill changes was erased")


def _audited() -> list[tuple[str, str, int]] | None:
    """What the audit log says was written since the ledger was last erased, oldest first:
    ``("line", digest, 0)`` or ``("compacted", digest, rows kept)``. None when it cannot be read."""
    try:
        from agents.core.security.auth_audit import _resolve_sink

        out: list[tuple[str, str, int]] = []
        for action in _resolve_sink().actions("skill."):
            what, found, digest = action.rpartition(" line=")
            if what == _ERASED:
                out = []
            elif found and len(digest) == 64:
                kept = what.removeprefix(_COMPACTED)
                out.append(("line", digest, 0) if kept == what else ("compacted", digest, int(kept)))
        return out
    except Exception:
        logger.warning("skill ledger: the audit log could not be read", exc_info=True)
        return None


__all__ = ["ABSENT", "PLACING", "PerThread", "SkillLedgerError", "SkillMutationLedger", "file_changes", "ledger", "mutation",
           "note_erased", "skill_folder_of", "tree_changes"]
