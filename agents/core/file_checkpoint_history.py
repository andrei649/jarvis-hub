"""Private checkpoint index over owned payloads and bounded legacy snapshots.

This is a storage/effect primitive, not an owner-facing authorization route. Callers
must retain their existing file.write kernel and durable approval mediation.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import math
import os
import secrets
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .file_tools import FileScope, Snapshot, SnapshotStore

from .checkpoint_windows_write import (
    close_handle,
    is_reparse_or_link,
    open_dir_child,
    open_dir_path,
    stat_child,
    stat_file_ids,
    win_locked,
    win_parent_fd,
    win_replace,
    win_state,
    win_unlink_at,
)
from .security.store_seal import open_file, sealed_size

logger = logging.getLogger("jarvis.file_checkpoints")

if sys.platform != "win32":
    import fcntl

HISTORY_SUPPORTED = sys.platform == "win32" or hasattr(os, "O_DIRECTORY")
_DEFAULT_FILE_MODE = 0o666 if os.name == "nt" else 0o644
MAX_CAPTURE_BYTES = 16 * 1024 * 1024
MAX_SCOPE_BYTES = 128 * 1024 * 1024
MAX_SCOPE_FILES = 2000
MAX_SCOPE_DEPTH = 16
MAX_SCAN_SECONDS = 10
SCOPE_POLICY_VERSION = 1
MAX_NAMED_SKIPS = 50
_EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", ".worktrees", ".venv", "venv", "node_modules",
    "vendor", "__pycache__", ".mypy_cache", ".pytest_cache", "build", "dist", "logs",
})
_EXCLUDED_SUFFIXES = frozenset({
    ".zip", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".mp4", ".mov", ".pdf",
    ".sqlite", ".db", ".so", ".dylib", ".exe", ".pyc", ".parquet",
})
_lock_state = threading.local()


class CheckpointRefusal(Exception):
    """An exact physical state/scope fence refused the effect."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class CapturedPreimage:
    """Snapshot plus the exact scope-root inode observed before authorization."""

    snapshot: Snapshot
    root_dev: int | str
    root_ino: int | str


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fingerprint(state: tuple[bool, str, int, int, bytes]) -> list:
    return [*state[:4]]


def _valid_expected(value: object) -> bool:
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return False
    exists, sha, size, mode = value
    return (type(exists) is bool and isinstance(sha, str) and len(sha) == 64
            and all(c in "0123456789abcdef" for c in sha)
            and type(size) is int and 0 <= size <= MAX_CAPTURE_BYTES
            and type(mode) is int and 0 <= mode <= 0o7777
            and (exists or (sha, size, mode) == (_sha(b""), 0, 0)))


def _canonical_selection(paths: object) -> bool:
    if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= 500:
        return False
    seen: set[str] = set()
    for path in paths:
        if (not isinstance(path, str) or not path or len(path) > 4096
                or path in seen or "\\" in path
                or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or path.startswith("/") or PurePosixPath(path).as_posix() != path
                or any(part in ("", ".", "..") for part in path.split("/"))):
            return False
        seen.add(path)
    return True


def _checkout_label(root: Path) -> tuple[str | None, str | None]:
    from .worktrees import checkout_label

    branch, mark = checkout_label(root)
    printable = branch is not None and len(branch) <= 255 and branch.isprintable()
    return (branch if printable else None), mark


@contextlib.contextmanager
def _locked(directory: Path):
    if not HISTORY_SUPPORTED:
        raise CheckpointRefusal("history_unsupported_platform")
    if sys.platform == "win32":
        held = getattr(_lock_state, "held", None)
        if held is None:
            held = {}
            _lock_state.held = held
        with win_locked(directory, held, CheckpointRefusal):
            yield
        return
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY
                           | getattr(os, "O_NOFOLLOW", 0))
    identity = os.fstat(directory_fd)
    path_key = str(directory.absolute())
    key = (path_key, identity.st_dev, identity.st_ino)
    fd = None
    acquired = False
    try:
        held = getattr(_lock_state, "held", None)
        if held is None:
            held = {}
            _lock_state.held = held
        if any(other[0] == path_key and other != key for other in held):
            raise CheckpointRefusal("history_store_changed")
        if key in held:
            current = os.stat(directory, follow_symlinks=False)
            if (not stat.S_ISDIR(current.st_mode)
                    or (current.st_dev, current.st_ino) != key[1:]):
                raise CheckpointRefusal("history_store_changed")
            held[key] += 1
            try:
                yield
            finally:
                held[key] -= 1
            return
        # Anchor the stable lock to the opened root; a swapped path must never
        # create history.lock in an unrelated directory through a symlink.
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open("history.lock", flags | os.O_CREAT | os.O_EXCL,
                         0o600, dir_fd=directory_fd)
        except FileExistsError:
            # Separate exclusive creation from opening the existing file: macOS
            # openat(O_CREAT) may report ENOENT during concurrent first creation.
            fd = os.open("history.lock", flags, dir_fd=directory_fd)
        lock_info = os.fstat(fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
            raise CheckpointRefusal("history_lock_invalid")
        fcntl.flock(fd, fcntl.LOCK_EX)
        acquired = True
        current = os.stat(directory, follow_symlinks=False)
        named_lock = os.stat("history.lock", dir_fd=directory_fd, follow_symlinks=False)
        if (not stat.S_ISDIR(current.st_mode)
                or (current.st_dev, current.st_ino) != key[1:]
                or (named_lock.st_dev, named_lock.st_ino) != (lock_info.st_dev, lock_info.st_ino)):
            raise CheckpointRefusal("history_store_changed")
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        if fd is not None:
            os.close(fd)
        os.close(directory_fd)


@contextlib.contextmanager
def _parent_fd(root: Path, target: Path, identity: tuple[int | str, int | str], *, create: bool):
    if sys.platform == "win32":
        with win_parent_fd(root, target, identity, create=create, refusal_cls=CheckpointRefusal) as item:
            yield item
        return
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise CheckpointRefusal("outside_scope") from exc
    if not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
        raise CheckpointRefusal("outside_scope")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow)
    opened = [directory]
    try:
        info = os.fstat(directory)
        if stat_file_ids(info) != identity:
            raise CheckpointRefusal("root_changed")
        for part in relative.parts[:-1]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, mode=0o755, dir_fd=directory)
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | nofollow,
                                dir_fd=directory)
            opened.append(directory)
        yield directory, relative.parts[-1]
    except (OSError, NotImplementedError) as exc:
        raise CheckpointRefusal("path_changed") from exc
    finally:
        for fd in reversed(opened):
            os.close(fd)


def _state(parent: int, name: str, *, max_bytes: int,
           expected_dev: int | str | None = None,
           single_link: bool = False) -> tuple[bool, str, int, int, bytes]:
    if sys.platform == "win32":
        return win_state(
            parent, name, max_bytes=max_bytes, max_capture_bytes=MAX_CAPTURE_BYTES,
            refusal_cls=CheckpointRefusal, expected_dev=expected_dev, single_link=single_link,
        )
    if type(max_bytes) is not int or max_bytes < 0 or max_bytes > MAX_CAPTURE_BYTES:
        raise CheckpointRefusal("checkpoint_too_large")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(name, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0),
                     dir_fd=parent)
    except FileNotFoundError:
        return False, _sha(b""), 0, 0, b""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise CheckpointRefusal("not_a_file")
        if expected_dev is not None and stat_file_ids(info)[0] != expected_dev:
            raise CheckpointRefusal("different_device")
        if single_link and info.st_nlink != 1:
            raise CheckpointRefusal("hard_link_excluded")
        if info.st_size > max_bytes:
            raise CheckpointRefusal("changed_since_checkpoint")
        with os.fdopen(os.dup(fd), "rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise CheckpointRefusal("changed_since_checkpoint")
        # The file may have changed while read; refuse rather than publish a mixed state.
        after = os.fstat(fd)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ):
            raise CheckpointRefusal("changed_since_checkpoint")
        return True, _sha(data), len(data), stat.S_IMODE(info.st_mode), data
    finally:
        os.close(fd)


def _set_mode(parent: int, temp: str, mode: int) -> None:
    """Give the file just made the mode the old one had.

    A Windows drive seen from WSL (and other mounts like it) gives every file the owner and the mode
    of the mount: the file we have just made is then reported as another user's and ``chmod`` is not
    permitted. There the mount decides, for the old file as for the new one, so nothing is widened.
    On any other refusal the change stops.
    """
    try:
        os.chmod(temp, mode, dir_fd=parent, follow_symlinks=False)
    except PermissionError:
        if os.stat(temp, dir_fd=parent, follow_symlinks=False).st_uid == os.geteuid():
            raise


def _replace(parent: int, name: str, data: bytes, mode: int) -> None:
    if sys.platform == "win32":
        win_replace(parent, name, data, mode)
        return
    temp = f".nerva-history-{secrets.token_hex(12)}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _set_mode(parent, temp, mode)
        os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=parent)
        raise


def _unlink_in_parent(parent: int, name: str) -> None:
    if sys.platform == "win32":
        win_unlink_at(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)
        os.fsync(parent)


class FileCheckpointHistory:
    """One index for actual FileTools mutations, backed by SnapshotStore refs."""

    def __init__(self, snapshots: SnapshotStore, scope: FileScope) -> None:
        from .checkpoint_payloads import CheckpointPayloadStore

        self.snapshots = snapshots
        self.payloads = CheckpointPayloadStore(snapshots)
        self.scope = scope
        self._db = snapshots.directory / "history.sqlite3"

    def session_diff(self, root: Path, *, stat_only: bool = False,
                     max_bytes: int = 65536,
                     paths: tuple[str, ...] | None = None) -> dict:
        """Compare the oldest retained full-scope preimage to today's bounded tree.

        This is an approximate project history, not a per-chat attribution. Its
        reader never enters the write-capable history connection or lock.
        None compares all verified rows; an empty tuple compares zero rows.
        """
        from .checkpoint_session_diff import session_diff

        return session_diff(self, root, stat_only=stat_only, max_bytes=max_bytes,
                            paths=paths)

    @contextlib.contextmanager
    def _connection(self):
        directory = self.snapshots.directory
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if is_reparse_or_link(self._db):
            raise CheckpointRefusal("history_store_invalid")
        if not self._db.exists():
            fd = os.open(self._db, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        connection = sqlite3.connect(self._db)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("""CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY, path TEXT NOT NULL, root TEXT NOT NULL,
                root_dev INTEGER NOT NULL, root_ino INTEGER NOT NULL,
                op TEXT NOT NULL, pre_ref TEXT NOT NULL, status TEXT NOT NULL,
                post_existed INTEGER, post_sha TEXT, post_size INTEGER, post_mode INTEGER,
                undo_ref TEXT, source_kind TEXT NOT NULL, tool_turn TEXT,
                created_at REAL NOT NULL
            )""")
            connection.execute("CREATE INDEX IF NOT EXISTS entries_path ON entries(path, id)")
            connection.execute("""CREATE TABLE IF NOT EXISTS groups (
                id TEXT PRIMARY KEY, root TEXT NOT NULL, root_dev INTEGER NOT NULL,
                root_ino INTEGER NOT NULL, source_kind TEXT NOT NULL,
                source_key TEXT NOT NULL, status TEXT NOT NULL,
                created_at REAL NOT NULL, finished_at REAL,
                excluded INTEGER NOT NULL DEFAULT 0, note TEXT,
                policy_version INTEGER NOT NULL DEFAULT 1,
                undo_group_id TEXT
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS group_files (
                group_id TEXT NOT NULL, path TEXT NOT NULL,
                pre_ref TEXT, pre_existed INTEGER NOT NULL,
                post_existed INTEGER, post_sha TEXT, post_size INTEGER,
                post_mode INTEGER, change_kind TEXT,
                undo_ref TEXT, restore_status TEXT,
                PRIMARY KEY (group_id, path)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS group_exclusions (
                group_id TEXT NOT NULL, path TEXT NOT NULL,
                PRIMARY KEY (group_id, path)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS group_runs (
                id TEXT PRIMARY KEY, group_id TEXT NOT NULL, target TEXT,
                argv_sha256 TEXT, status TEXT NOT NULL,
                started_at REAL NOT NULL, finished_at REAL
            )""")
            for table in ("entries", "groups"):
                # H643: the branch it happened on, and which worktree that was. Labels, never authority.
                present = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                for column in ("branch", "tree_mark"):
                    if column not in present:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            if "remote" not in {row[1] for row in connection.execute("PRAGMA table_info(groups)")}:
                # H442: set for a folder of another machine; what it takes to put its files back.
                connection.execute("ALTER TABLE groups ADD COLUMN remote TEXT")
            connection.commit()
            yield connection
        finally:
            connection.close()

    def _put_blob(self, data: bytes) -> str:
        from .checkpoint_payloads import PayloadRefusal

        try:
            return self.payloads.put_blob(data)
        except PayloadRefusal as exc:
            raise CheckpointRefusal("snapshot_changed") from exc

    def _take_checkpoint(self, target: Path, *, existed: bool, data: bytes,
                         mode: int, now: float | None = None) -> Snapshot:
        from .checkpoint_payloads import PayloadRefusal

        try:
            return self.payloads.take_captured(target, existed=existed, data=data,
                                               mode=mode, now=now)
        except PayloadRefusal as exc:
            raise CheckpointRefusal("snapshot_changed") from exc

    def load_snapshot(self, ref: str) -> Snapshot | None:
        """Read checkpoint metadata, including bounded pre-upgrade records."""
        from .checkpoint_payloads import PayloadRefusal

        try:
            owned = self.payloads.load(ref)
        except PayloadRefusal:
            return None
        return owned if owned is not None else self._legacy_load_snapshot(ref)

    def _legacy_load_snapshot(self, ref: str) -> Snapshot | None:
        """Absence-only compatibility reader; corrupt owned data never reaches it."""
        from .file_tools import Snapshot, _is_ref

        if not _is_ref(ref):
            return None
        if sys.platform == "win32":
            directory = None
            try:
                directory = open_dir_path(self.snapshots.directory, create=False)
                if directory is None:
                    return None
                exists, _, _, _, data = win_state(
                    directory, f"{ref}.json", max_bytes=65536, max_capture_bytes=MAX_CAPTURE_BYTES,
                    refusal_cls=CheckpointRefusal, single_link=True,
                )
                if not exists:
                    return None
                raw = json.loads(data)
                if (not isinstance(raw, dict)
                        or set(raw) != {"path", "existed", "blob_sha", "size", "mode", "created_at"}
                        or not isinstance(raw["path"], str) or len(raw["path"]) > 4096
                        or not Path(raw["path"]).is_absolute()
                        or str(Path(raw["path"])) != raw["path"]
                        or ".." in Path(raw["path"]).parts
                        or any(ord(c) < 32 or ord(c) == 127 for c in raw["path"])
                        or type(raw["existed"]) is not bool or not _is_ref(raw["blob_sha"])
                        or type(raw["size"]) is not int or not 0 <= raw["size"] <= MAX_CAPTURE_BYTES
                        or type(raw["mode"]) is not int or not 0 <= raw["mode"] <= 0o7777
                        or type(raw["created_at"]) not in (int, float)
                        or not math.isfinite(raw["created_at"]) or raw["created_at"] < 0
                        or (not raw["existed"] and (raw["blob_sha"], raw["size"], raw["mode"])
                            != (_sha(b""), 0, 0))):
                    return None
                snap = Snapshot(**{**raw, "created_at": float(raw["created_at"])})
                return snap if snap.ref == ref else None
            except (OSError, CheckpointRefusal, ValueError, TypeError, OverflowError):
                return None
            finally:
                close_handle(directory)
        directory = record = None
        try:
            directory = os.open(self.snapshots.directory, os.O_RDONLY | os.O_DIRECTORY
                                | getattr(os, "O_NOFOLLOW", 0))
            record = os.open(f"{ref}.json", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
            before = os.fstat(record)
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or before.st_size > 65536):
                return None
            with os.fdopen(os.dup(record), "rb") as stream:
                data = stream.read(65537)
            after = os.fstat(record)
            if (len(data) > 65536 or (before.st_dev, before.st_ino, before.st_size,
                                    before.st_mtime_ns) !=
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                return None
            raw = json.loads(data)
            if (not isinstance(raw, dict)
                    or set(raw) != {"path", "existed", "blob_sha", "size", "mode", "created_at"}
                    or not isinstance(raw["path"], str) or len(raw["path"]) > 4096
                    or not Path(raw["path"]).is_absolute()
                    or str(Path(raw["path"])) != raw["path"]
                    or ".." in Path(raw["path"]).parts
                    or any(ord(c) < 32 or ord(c) == 127 for c in raw["path"])
                    or type(raw["existed"]) is not bool or not _is_ref(raw["blob_sha"])
                    or type(raw["size"]) is not int or not 0 <= raw["size"] <= MAX_CAPTURE_BYTES
                    or type(raw["mode"]) is not int or not 0 <= raw["mode"] <= 0o7777
                    or type(raw["created_at"]) not in (int, float)
                    or not math.isfinite(raw["created_at"]) or raw["created_at"] < 0
                    or (not raw["existed"] and (raw["blob_sha"], raw["size"], raw["mode"])
                        != (_sha(b""), 0, 0))):
                return None
            snap = Snapshot(**{**raw, "created_at": float(raw["created_at"])})
            return snap if snap.ref == ref else None
        except (OSError, ValueError, TypeError, OverflowError):
            return None
        finally:
            if record is not None:
                os.close(record)
            if directory is not None:
                os.close(directory)

    def snapshot_blob(self, snap: Snapshot) -> bytes | None:
        """Read an indexed preimage or undo through the bounded history reader."""
        return self._blob_bytes(snap.blob_sha, snap.size)

    def _blob_bytes(self, sha: object, size: object) -> bytes | None:
        from .checkpoint_payloads import PayloadRefusal

        try:
            owned = self.payloads.blob(sha, size)
        except PayloadRefusal:
            return None
        return owned if owned is not None else self._legacy_blob_bytes(sha, size)

    def _legacy_blob_bytes(self, sha: object, size: object) -> bytes | None:
        """Verify a bounded regular blob without following a corrupted store path."""
        from .file_tools import _is_ref

        if not _is_ref(sha) or type(size) is not int or not 0 <= size <= MAX_CAPTURE_BYTES:
            return None
        if sys.platform == "win32":
            directory = parent = None
            try:
                directory = open_dir_path(self.snapshots.directory, create=False)
                if directory is None:
                    return None
                parent = open_dir_child(directory, "blobs", create=False)
                if parent is None:
                    return None
                # H495: the copy of a file that holds a credential is encrypted, so it is longer.
                exists, _stored_sha, _stored_size, _, data = _state(
                    parent, sha, max_bytes=min(max(size, sealed_size(size)), MAX_CAPTURE_BYTES), single_link=True)
                data = open_file(data)
                return data if exists and _sha(data) == sha and len(data) == size else None
            except (OSError, CheckpointRefusal):
                return None
            finally:
                close_handle(parent)
                close_handle(directory)
        directory = parent = None
        try:
            directory = os.open(self.snapshots.directory, os.O_RDONLY | os.O_DIRECTORY
                                | getattr(os, "O_NOFOLLOW", 0))
            parent = os.open("blobs", os.O_RDONLY | os.O_DIRECTORY
                             | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory)
            # H495: the copy of a file that holds a credential is encrypted, so it is longer.
            exists, _stored_sha, _stored_size, _, data = _state(
                parent, sha, max_bytes=min(max(size, sealed_size(size)), MAX_CAPTURE_BYTES), single_link=True)
            data = open_file(data)
            return data if exists and _sha(data) == sha and len(data) == size else None
        except (OSError, CheckpointRefusal):
            return None
        finally:
            if parent is not None:
                os.close(parent)
            if directory is not None:
                os.close(directory)

    @staticmethod
    def _group_root(root: Path) -> tuple[Path, tuple[int | str, int | str]]:
        root = Path(root)
        if (not root.is_absolute() or root == Path("/")
                or (root.drive and root == Path(root.drive.upper() + "\\"))
                or root == Path.home()):
            raise CheckpointRefusal("scope_too_broad")
        if is_reparse_or_link(root):
            raise CheckpointRefusal("scope_changed")
        info = os.stat(root, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise CheckpointRefusal("scope_changed")
        return root, stat_file_ids(info)

    def _protected_scope_paths(self, root: Path) -> set[str]:
        """Exclude this store and runtime state, including not-yet-created paths."""
        from .paths import data_root

        store = self.snapshots.directory.resolve()
        runtime = data_root().resolve()
        if root in (store, runtime) or store in root.parents:
            raise CheckpointRefusal("private_scope")
        protected = set()
        for path in (store, runtime):
            if root in path.parents:
                protected.add(path.relative_to(root).as_posix())
        return protected

    def _scan_group(self, root: Path, identity: tuple[int | str, int | str]) -> tuple[dict, set[str]]:
        """Bounded observed regular files. Unknown paths are never restore candidates."""
        from .file_tools import FileScopeError

        found: dict[str, tuple[str, int, int, bytes]] = {}
        excluded = self._protected_scope_paths(root)
        total = 0
        visited = 0
        started = time.monotonic()
        def walk_error(error: OSError) -> None:
            raise CheckpointRefusal("scope_scan_failed") from error

        for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
            if time.monotonic() - started > MAX_SCAN_SECONDS:
                raise CheckpointRefusal("scope_scan_timeout")
            dirs.sort()
            files.sort()
            relative_dir = Path(directory).relative_to(root)
            kept = []
            for name in dirs:
                child = Path(directory) / name
                rel_child = (relative_dir / name).as_posix()
                try:
                    other_device = stat_file_ids(os.stat(child, follow_symlinks=False))[0] != identity[0]
                except OSError:
                    other_device = True
                if (name in _EXCLUDED_DIRS or name.startswith(".nerva-history-")
                        or is_reparse_or_link(child) or other_device
                        or len(relative_dir.parts) >= MAX_SCOPE_DEPTH
                        or any(rel_child == prefix or rel_child.startswith(prefix + "/")
                               for prefix in excluded)):
                    excluded.add(rel_child)
                else:
                    kept.append(name)
            dirs[:] = kept
            for name in files:
                visited += 1
                if visited > MAX_SCOPE_FILES:
                    raise CheckpointRefusal("scope_file_limit")
                path = Path(directory) / name
                rel = path.relative_to(root).as_posix()
                if (path.suffix.lower() in _EXCLUDED_SUFFIXES
                        or any(rel == prefix or rel.startswith(prefix + "/")
                               for prefix in excluded)):
                    excluded.add(rel)
                    continue
                try:
                    if self.scope.resolve(str(path)) != path:
                        excluded.add(rel)
                        continue
                    with _parent_fd(root, path, identity, create=False) as (parent, leaf):
                        info = (
                            stat_child(parent, leaf) if sys.platform == "win32"
                            else os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                        )
                        if info.st_size > MAX_CAPTURE_BYTES:
                            excluded.add(rel)
                            continue
                        if info.st_size > MAX_SCOPE_BYTES - total:
                            raise CheckpointRefusal("scope_byte_limit")
                        exists, sha, size, mode, data = _state(
                            parent, leaf, max_bytes=min(MAX_CAPTURE_BYTES, MAX_SCOPE_BYTES - total),
                            expected_dev=identity[0], single_link=True,
                        )
                    if not exists:
                        raise CheckpointRefusal("scope_changed")
                    if b"\x00" in data[:4096]:
                        excluded.add(rel)
                        continue
                except (FileScopeError, CheckpointRefusal, OSError) as exc:
                    if isinstance(exc, CheckpointRefusal) and exc.reason in {
                        "root_changed", "scope_byte_limit"
                    }:
                        raise
                    excluded.add(rel)
                    continue
                found[rel] = (sha, size, mode, data)
                total += size
                if total > MAX_SCOPE_BYTES:
                    raise CheckpointRefusal("scope_byte_limit")
        info = os.stat(root, follow_symlinks=False)
        if is_reparse_or_link(root) or stat_file_ids(info) != identity:
            raise CheckpointRefusal("root_changed")
        return found, excluded

    def begin_scope(self, root: Path, *, source_kind: str,
                    source_key: str, target: str | None = None,
                    argv_sha256: str | None = None,
                    cancelled: threading.Event | None = None) -> dict:
        """Persist a full scoped preimage before a trusted local physical spawn."""
        root, identity = self._group_root(root)
        self._protected_scope_paths(root)
        if self.scope.roots != (root,):
            raise CheckpointRefusal("scope_changed")
        if source_kind not in ("terminal_invocation", "terminal_task", "terminal_turn") or (
            not isinstance(source_key, str) or not 1 <= len(source_key) <= 192
        ):
            raise CheckpointRefusal("invalid_source")
        if target is not None and (not isinstance(target, str) or len(target) > 64):
            raise CheckpointRefusal("invalid_source")
        if argv_sha256 is not None and (
            not isinstance(argv_sha256, str) or len(argv_sha256) != 64
            or any(c not in "0123456789abcdef" for c in argv_sha256)
        ):
            raise CheckpointRefusal("invalid_source")
        group_id = secrets.token_hex(16)
        run_id = secrets.token_hex(16)
        with _locked(self.snapshots.directory), self._connection() as db:
            overlap = False
            scanned = None
            label = _checkout_label(root)
            if source_kind in {"terminal_turn", "terminal_task"}:
                db.row_factory = sqlite3.Row
                active = db.execute("""SELECT id FROM groups WHERE root=?
                    AND root_dev=? AND root_ino=? AND source_kind=? AND source_key=?
                    AND status IN ('ready', 'running')""",
                    (str(root), *identity, source_kind, source_key)).fetchall()
                overlap = bool(active)
                if active:
                    db.executemany("UPDATE groups SET note='non_composable_overlap' WHERE id=?",
                                   [(item["id"],) for item in active])
                previous = db.execute("""SELECT * FROM groups
                    WHERE root=? AND root_dev=? AND root_ino=?
                    AND source_kind=? AND source_key=? AND status='finished'
                    AND note IS NULL
                    AND policy_version=?
                    ORDER BY created_at DESC LIMIT 1""",
                    (str(root), *identity, source_kind, source_key,
                     SCOPE_POLICY_VERSION)).fetchone()
                if (previous is not None and not overlap
                        and previous["tree_mark"] == label[1]):
                    scanned = self._scan_group(root, identity)
                if scanned is not None and self._unchanged_since(
                        db, dict(previous), scanned, source_key):
                    # Sequential commands share the original preimage. A
                    # concurrently running group is never composed into it, and
                    # neither is a file somebody else changed in between: undoing
                    # the group would then take that change too.
                    db.execute("UPDATE groups SET status='running' WHERE id=?",
                               (previous["id"],))
                    db.execute("""INSERT INTO group_runs
                        (id, group_id, target, argv_sha256, status, started_at)
                        VALUES (?, ?, ?, ?, 'running', ?)""",
                        (run_id, previous["id"], target, argv_sha256, time.time()))
                    db.commit()
                    covered = db.execute("""SELECT COUNT(*) FROM group_files
                        WHERE group_id=? AND pre_existed=1""", (previous["id"],)).fetchone()[0]
                    return {"id": previous["id"], "run_id": run_id, "root": str(root),
                            "root_identity": identity, "status": "running",
                            "covered": covered, "excluded": previous["excluded"],
                            "reused": True}
            db.execute("""INSERT INTO groups
                (id, root, root_dev, root_ino, source_kind, source_key,
                 status, created_at, note, branch, tree_mark)
                VALUES (?, ?, ?, ?, ?, ?, 'capturing', ?, ?, ?, ?)""",
                (group_id, str(root), *identity, source_kind, source_key,
                 time.time(), "non_composable_overlap" if overlap else None, *label))
            db.execute("""INSERT INTO group_runs
                (id, group_id, target, argv_sha256, status, started_at)
                VALUES (?, ?, ?, ?, 'capturing', ?)""",
                (run_id, group_id, target, argv_sha256, time.time()))
            db.commit()
            try:
                observed, excluded_paths = scanned or self._scan_group(root, identity)
                self._require_room(db, len(observed))
                kept = dict(db.execute("""SELECT path, pre_ref FROM group_files WHERE pre_ref IS NOT NULL
                    AND group_id=(SELECT id FROM groups WHERE root=? AND root_dev=? AND root_ino=? AND id<>?
                        AND source_kind<>'file_turn' ORDER BY created_at DESC LIMIT 1)""",
                    (str(root), *identity, group_id)).fetchall())
                for rel, (_, _, mode, data) in observed.items():
                    snap = self._kept_copy(kept.get(rel), root / rel, data, mode) or self._take_checkpoint(
                        root / rel, existed=True, data=data, mode=mode
                    )
                    db.execute("""INSERT INTO group_files
                        (group_id, path, pre_ref, pre_existed) VALUES (?, ?, ?, 1)""",
                        (group_id, rel, snap.ref))
                db.executemany("""INSERT INTO group_exclusions (group_id, path)
                    VALUES (?, ?)""", [(group_id, path) for path in excluded_paths])
                abandoned = cancelled is not None and cancelled.is_set()
                db.execute("""UPDATE groups SET status=?, excluded=?,
                    note=CASE WHEN note='non_composable_overlap' THEN note
                              WHEN ? THEN 'capture_cancelled' ELSE note END,
                    finished_at=? WHERE id=?""",
                    ("no_process" if abandoned else "ready", len(excluded_paths),
                     abandoned, time.time() if abandoned else None, group_id))
                db.execute("UPDATE group_runs SET status=?, finished_at=? WHERE id=?",
                           ("no_process" if abandoned else "ready",
                            time.time() if abandoned else None, run_id))
                db.commit()
            except BaseException:
                db.execute("UPDATE groups SET status='incomplete', note='pre_capture_failed' WHERE id=?",
                           (group_id,))
                db.execute("UPDATE group_runs SET status='incomplete' WHERE id=?", (run_id,))
                db.commit()
                raise
        return {"id": group_id, "run_id": run_id, "root": str(root),
                "root_identity": identity,
                "status": "no_process" if abandoned else "ready", "covered": len(observed),
                "excluded": len(excluded_paths), "reused": False}

    @staticmethod
    def _require_room(db: sqlite3.Connection, files: int) -> None:
        """Refuse a checkpoint that would leave an index too long to restore from or to clear."""
        from .checkpoint_inventory import MAX_INDEX_ROWS

        rows = db.execute("SELECT COUNT(*) FROM group_files").fetchone()[0]
        if rows + 2 * files > MAX_INDEX_ROWS:           # every file could be replaced by a new one
            raise CheckpointRefusal("checkpoint_store_full")

    def _kept_copy(self, ref: str | None, target: Path, data: bytes, mode: int) -> Snapshot | None:
        """The copy the command before this one kept, when the file is still exactly that."""
        from .checkpoint_payloads import PayloadRefusal

        try:                      # the checkpoints' own store alone: nothing else may prune what this rests on
            snap = self.payloads.load(ref) if ref else None
            same = (snap is not None and snap.existed and snap.path == str(target)
                    and (snap.size, snap.mode, snap.blob_sha) == (len(data), mode, _sha(data))
                    and self.payloads.blob(snap.blob_sha, snap.size) == data)
        except PayloadRefusal:
            return None
        return snap if same else None

    def _unchanged_since(self, db: sqlite3.Connection, group: dict,
                         scanned: tuple[dict, set[str]], turn: str) -> bool:
        """Whether every file the finished *group* covers is still as its last command left it.

        A change that this turn's own file tools made, and nothing else since, does not count."""
        observed, excluded = scanned
        outside = {path for (path,) in db.execute(
            "SELECT path FROM group_exclusions WHERE group_id=?", (group["id"],))} | excluded
        left = {row["path"]: (bool(row["post_existed"]), row["post_sha"], row["post_size"], row["post_mode"])
                for row in db.execute("SELECT * FROM group_files WHERE group_id=?", (group["id"],))
                if row["post_existed"] is not None}
        absent = (False, _sha(b""), 0, 0)
        for rel in {*left, *observed}:
            if any(rel == prefix or rel.startswith(prefix + "/") for prefix in outside):
                continue
            expected = left.get(rel, absent)
            now = (True, *observed[rel][:3]) if rel in observed else absent
            if now == expected:
                continue
            for entry in db.execute("""SELECT * FROM entries WHERE path=? AND root=? AND root_dev=?
                    AND root_ino=? AND tool_turn=? AND status='applied' ORDER BY id""",
                    (str(Path(group["root"]) / rel), group["root"], group["root_dev"], group["root_ino"], turn)):
                if self._entry_pre(entry) == expected:
                    expected = self._entry_post(entry)
            if now != expected:
                return False
        return True

    def _entry_pre(self, entry: Mapping | sqlite3.Row) -> tuple | None:
        snap = self.load_snapshot(entry["pre_ref"])
        return (snap.existed, snap.blob_sha, snap.size, snap.mode) if snap is not None else None

    @staticmethod
    def _entry_post(entry: Mapping | sqlite3.Row) -> tuple:
        return (bool(entry["post_existed"]), entry["post_sha"], entry["post_size"], entry["post_mode"])

    def _join_turn(self, db: sqlite3.Connection, entry_id: int) -> None:
        """Keep the file changes of one turn in one checkout as one checkpoint (H643).

        It exists from the turn's second change on; each change stays a checkpoint of its own
        too. A file that somebody else changed between two of them starts another one, so
        undoing the turn never takes that change with it."""
        db.row_factory = sqlite3.Row
        entry = db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not entry["tool_turn"]:
            return
        try:
            self._group_root(Path(entry["root"]))
        except (OSError, CheckpointRefusal):
            return                       # no group of a folder this broad can be restored
        place = (entry["root"], entry["root_dev"], entry["root_ino"])
        group = db.execute("""SELECT id, status, tree_mark FROM groups WHERE root=? AND root_dev=?
            AND root_ino=? AND source_kind='file_turn' AND source_key=?
            ORDER BY rowid DESC LIMIT 1""", (*place, entry["tool_turn"])).fetchone()
        group_id = (group["id"] if group is not None and group["status"] == "finished"
                    and group["tree_mark"] == entry["tree_mark"] else None)
        pending = [entry]
        if group_id is None:
            pending = db.execute("""SELECT * FROM entries WHERE root=? AND root_dev=? AND root_ino=?
                AND tool_turn=? AND tree_mark IS ? AND status='applied' AND id<=? AND NOT EXISTS (
                    SELECT 1 FROM group_runs WHERE target='file:' || entries.id)
                ORDER BY id""", (*place, entry["tool_turn"], entry["tree_mark"], entry_id)).fetchall()
            if len(pending) < 2:
                return
        for item in pending:
            pre, post = self._entry_pre(item), self._entry_post(item)
            if pre is None:
                return
            rel = Path(item["path"]).relative_to(item["root"]).as_posix()
            known = db.execute("SELECT * FROM group_files WHERE group_id=? AND path=?",
                               (group_id, rel)).fetchone() if group_id is not None else None
            if known is not None and self._entry_post(known) != pre:
                group_id = known = None
            if group_id is None:
                group_id = secrets.token_hex(16)
                db.execute("""INSERT INTO groups (id, root, root_dev, root_ino, source_kind,
                    source_key, status, created_at, finished_at, branch, tree_mark)
                    VALUES (?, ?, ?, ?, 'file_turn', ?, 'finished', ?, ?, ?, ?)""",
                    (group_id, *place, item["tool_turn"], item["created_at"], time.time(),
                     item["branch"], item["tree_mark"]))
            if known is not None:
                before = (self._entry_pre(known) if known["pre_existed"] else (False, _sha(b""), 0, 0))
            else:
                before = pre
                db.execute("INSERT INTO group_files (group_id, path, pre_ref, pre_existed) VALUES (?, ?, ?, ?)",
                           (group_id, rel, item["pre_ref"] if pre[0] else None, int(pre[0])))
            change = ("unchanged" if before == post else "deleted" if not post[0]
                      else "modified" if before and before[0] else "created")
            db.execute("""UPDATE group_files SET post_existed=?, post_sha=?, post_size=?, post_mode=?,
                change_kind=? WHERE group_id=? AND path=?""", (int(post[0]), *post[1:], change, group_id, rel))
            db.execute("""INSERT INTO group_runs (id, group_id, target, status, started_at, finished_at)
                VALUES (?, ?, ?, 'finished', ?, ?)""",
                (secrets.token_hex(16), group_id, f"file:{item['id']}", item["created_at"], time.time()))
            db.execute("UPDATE groups SET finished_at=? WHERE id=?", (time.time(), group_id))

    def mark_scope_no_process(self, group_id: str, *, reason: str,
                              run_id: str | None = None) -> None:
        with _locked(self.snapshots.directory), self._connection() as db:
            db.execute("""UPDATE groups SET status='no_process', note=?, finished_at=?
                WHERE id=? AND status='ready'""", (reason[:128], time.time(), group_id))
            db.execute("""UPDATE groups SET status='finished'
                WHERE id=? AND status='running'""", (group_id,))
            if run_id is not None:
                db.execute("""UPDATE group_runs SET status='no_process', finished_at=?
                    WHERE id=? AND group_id=?""", (time.time(), run_id, group_id))
            db.commit()

    def mark_scope_incomplete(self, group_id: str, *, reason: str,
                              run_id: str | None = None) -> None:
        with _locked(self.snapshots.directory), self._connection() as db:
            db.execute("""UPDATE groups SET status='incomplete', note=?, finished_at=?
                WHERE id=? AND status IN ('ready', 'running')""",
                       (reason[:128], time.time(), group_id))
            if run_id is not None:
                db.execute("""UPDATE group_runs SET status='incomplete', finished_at=?
                    WHERE id=? AND group_id=?""", (time.time(), run_id, group_id))
            db.commit()

    def finish_scope(self, group_id: str, *, reaped: bool,
                     run_id: str | None = None) -> dict:
        """Observe the scoped poststate only after process exit or confirmed reap."""
        with _locked(self.snapshots.directory), self._connection() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
            if row is None or row["status"] not in {"ready", "running"}:
                return {"id": group_id, "status": "incomplete", "reason": "group_not_ready"}
            if not reaped:
                db.execute("UPDATE groups SET status='incomplete', note='process_not_reaped' WHERE id=?",
                           (group_id,))
                if run_id is not None:
                    db.execute("""UPDATE group_runs SET status='incomplete', finished_at=?
                        WHERE id=? AND group_id=?""", (time.time(), run_id, group_id))
                db.commit()
                return {"id": group_id, "status": "incomplete", "reason": "process_not_reaped"}
            root = Path(row["root"])
            identity = row["root_dev"], row["root_ino"]
            try:
                if self._group_root(root)[1] != identity:
                    raise CheckpointRefusal("root_changed")
                observed, excluded_paths = self._scan_group(root, identity)
                permanent = {path for (path,) in db.execute(
                    "SELECT path FROM group_exclusions WHERE group_id=?", (group_id,)
                )}
                def outside_coverage(path: str) -> bool:
                    return any(path == prefix or path.startswith(prefix + "/")
                               for prefix in permanent)

                for rel in tuple(observed):
                    if outside_coverage(rel):
                        observed.pop(rel)
                db.executemany("""INSERT OR IGNORE INTO group_exclusions (group_id, path)
                    VALUES (?, ?)""", [(group_id, path) for path in excluded_paths])
                pre = {item["path"]: item for item in db.execute(
                    "SELECT * FROM group_files WHERE group_id=?", (group_id,)
                )}
                modified = created = deleted = 0
                for rel, item in pre.items():
                    post = observed.pop(rel, None)
                    if not item["pre_existed"]:
                        if post is None:
                            self._put_blob(b"")  # as every other deletion branch does
                            db.execute("""UPDATE group_files SET post_existed=0,
                                post_sha=?, post_size=0, post_mode=0,
                                change_kind='unchanged' WHERE group_id=? AND path=?""",
                                (_sha(b""), group_id, rel))
                        else:
                            sha, size, mode, data = post
                            self._put_blob(data)
                            db.execute("""UPDATE group_files SET post_existed=1,
                                post_sha=?, post_size=?, post_mode=?,
                                change_kind='created' WHERE group_id=? AND path=?""",
                                (sha, size, mode, group_id, rel))
                            created += 1
                        continue
                    snap = self.load_snapshot(item["pre_ref"])
                    if snap is None or snap.path != str(root / rel):
                        raise CheckpointRefusal("snapshot_changed")
                    if post is None:
                        # A now-excluded/oversized path is unknown, never a deletion.
                        if (outside_coverage(rel) or rel in excluded_paths
                                or (root / rel).exists() or is_reparse_or_link(root / rel)):
                            excluded_paths.add(rel)
                            continue
                        self._put_blob(b"")
                        db.execute("""UPDATE group_files SET post_existed=0, post_sha=?,
                            post_size=0, post_mode=0, change_kind='deleted'
                            WHERE group_id=? AND path=?""", (_sha(b""), group_id, rel))
                        deleted += 1
                        continue
                    sha, size, mode, data = post
                    kind = "modified" if (sha, size, mode) != (
                        snap.blob_sha, snap.size, snap.mode
                    ) else "unchanged"
                    self._put_blob(data)
                    db.execute("""UPDATE group_files SET post_existed=1, post_sha=?,
                        post_size=?, post_mode=?, change_kind=?
                        WHERE group_id=? AND path=?""",
                        (sha, size, mode, kind, group_id, rel))
                    modified += kind == "modified"
                for rel, (sha, size, mode, data) in observed.items():
                    self._put_blob(data)
                    db.execute("""INSERT INTO group_files
                        (group_id, path, pre_existed, post_existed, post_sha,
                         post_size, post_mode, change_kind)
                        VALUES (?, ?, 0, 1, ?, ?, ?, 'created')""",
                        (group_id, rel, sha, size, mode))
                    created += 1
                db.executemany("""INSERT OR IGNORE INTO group_exclusions (group_id, path)
                    VALUES (?, ?)""", [(group_id, path) for path in excluded_paths])
                exclusion_count = db.execute("""SELECT COUNT(*) FROM group_exclusions
                    WHERE group_id=?""", (group_id,)).fetchone()[0]
                db.execute("""UPDATE groups SET status='finished', excluded=?,
                    finished_at=? WHERE id=?""", (exclusion_count, time.time(), group_id))
                if run_id is not None:
                    db.execute("""UPDATE group_runs SET status='finished', finished_at=?
                        WHERE id=? AND group_id=?""", (time.time(), run_id, group_id))
                db.commit()
                return {"id": group_id, "status": "finished", "root": str(root),
                        "modified": modified, "created": created, "deleted": deleted,
                        "excluded": exclusion_count,
                        "coverage": "scoped_observation_not_command_causality"}
            except Exception as exc:
                db.rollback()
                db.execute("UPDATE groups SET status='incomplete', note=?, finished_at=? WHERE id=?",
                           (getattr(exc, "reason", "post_capture_failed"), time.time(), group_id))
                if run_id is not None:
                    db.execute("""UPDATE group_runs SET status='incomplete', finished_at=?
                        WHERE id=? AND group_id=?""", (time.time(), run_id, group_id))
                db.commit()
                return {"id": group_id, "status": "incomplete",
                        "reason": getattr(exc, "reason", "post_capture_failed")}

    def list_groups(self, *, root: Path | None = None, limit: int = 100) -> list[dict]:
        """Browse scoped groups; this view is not an approval to restore."""
        if not self._db.exists():
            return []
        limit = min(max(limit, 0), 500)
        with _locked(self.snapshots.directory), self._connection() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM groups ORDER BY created_at DESC LIMIT ?", (limit,))
            result = []
            for row in rows:
                item = dict(row)
                try:
                    path, identity = self._group_root(Path(item["root"]))
                except (OSError, CheckpointRefusal):
                    continue
                if (identity != (item["root_dev"], item["root_ino"])
                        or self.scope.roots != (path,)
                        or (root is not None and path != root)):
                    continue
                result.append(item)
            return result

    def _group_row(self, db: sqlite3.Connection, group_id: str) -> dict | None:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
        return dict(row) if row else None

    def list_group_runs(self, group_id: str) -> list[dict]:
        if not self._db.exists():
            return []
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._group_row(db, group_id)
            if row is None:
                return []
            try:
                root, identity = self._group_root(Path(row["root"]))
            except (OSError, CheckpointRefusal):
                return []
            if self.scope.roots != (root,) or identity != (
                row["root_dev"], row["root_ino"]
            ):
                return []
            db.row_factory = sqlite3.Row
            return [dict(item) for item in db.execute(
                "SELECT * FROM group_runs WHERE group_id=? ORDER BY started_at", (group_id,)
            )]

    def _group_targets(self, db: sqlite3.Connection, group_id: str) -> list[dict]:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("""SELECT * FROM group_files
            WHERE group_id=? AND change_kind IN ('modified', 'created', 'deleted')
            ORDER BY path""", (group_id,))]

    def _group_current(self, root: Path, identity: tuple[int, int], item: dict,
                       *, pre: bool = False, force: bool = False
                       ) -> tuple[bool, str, int, int, bytes]:
        path = root / item["path"]
        if any(item["path"] == prefix or item["path"].startswith(prefix + "/")
               for prefix in self._protected_scope_paths(root)):
            raise CheckpointRefusal("private_scope")
        if self.scope.resolve(str(path)) != path:
            raise CheckpointRefusal("scope_changed")
        with _parent_fd(root, path, identity, create=False) as (parent, name):
            return _state(parent, name, max_bytes=(
                MAX_CAPTURE_BYTES if pre or force else item["post_size"]
            ), expected_dev=identity[0], single_link=True)

    def _selected_group_targets(self, db: sqlite3.Connection, group_id: str,
                                paths: list[str] | tuple[str, ...] | None
                                ) -> tuple[list[dict], str | None]:
        targets = self._group_targets(db, group_id)
        pending = {item["path"]: item for item in targets
                   if item["restore_status"] != "restored"}
        if paths is None:
            return list(pending.values()), None
        if not _canonical_selection(paths):
            return [], "invalid_selection"
        if any(path not in pending for path in paths):
            return [], "unknown_or_restored_path"
        return [pending[path] for path in paths], None

    def _group_coverage(self, db: sqlite3.Connection, group_id: str,
                        excluded: int) -> dict:
        covered, restored = db.execute("""SELECT COUNT(*),
            COALESCE(SUM(CASE WHEN restore_status='restored' THEN 1 ELSE 0 END), 0)
            FROM group_files WHERE group_id=?
            AND change_kind IN ('modified', 'created', 'deleted')""",
            (group_id,)).fetchone()
        remaining = covered - restored
        return {"covered": covered, "restored_total": restored,
                "remaining": remaining, "complete": remaining == 0 and excluded == 0}

    def plan_group_restore(self, group_id: str, *, paths: list[str] | tuple[str, ...] | None = None,
                           force: bool = False) -> dict:
        """Read-only currentness; a future caller supplies reversible-tier authority."""
        if type(force) is not bool:
            return {"ok": False, "reason": "invalid_force"}
        if not self._db.exists():
            return {"ok": False, "reason": "unknown_checkpoint"}
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._group_row(db, group_id)
            if row is None or row["status"] not in {"finished", "partial"}:
                return {"ok": False, "reason": "unknown_checkpoint"}
            if row["note"] == "non_composable_overlap":
                return {"ok": False, "reason": "overlapping_scope"}
            if db.execute("""SELECT 1 FROM group_files WHERE group_id=?
                AND restore_status='prepared' LIMIT 1""", (group_id,)).fetchone():
                return {"ok": False, "reason": "uncertain_restore"}
            root = Path(row["root"])
            try:
                if (self._group_root(root)[1] != (row["root_dev"], row["root_ino"])
                        or self.scope.roots != (root,)):
                    raise CheckpointRefusal("scope_changed")
            except (OSError, CheckpointRefusal):
                return {"ok": False, "reason": "scope_changed"}
            identity = row["root_dev"], row["root_ino"]
            selected, selection_error = self._selected_group_targets(db, group_id, paths)
            if selection_error:
                return {"ok": False, "reason": selection_error}
            eligible = skipped = 0
            planned_paths = []
            current_fingerprints = {}
            for item in selected:
                snap = self.load_snapshot(item["pre_ref"]) if item["pre_ref"] else None
                before = self._blob_bytes(snap.blob_sha, snap.size) if snap else None
                after = self._blob_bytes(item["post_sha"], item["post_size"])
                valid_pre = (not item["pre_existed"] or
                             (snap is not None and snap.path == str(root / item["path"])
                              and before is not None))
                try:
                    current = self._group_current(root, identity, item, force=force)
                    current_ok = force or current[:4] == (
                        bool(item["post_existed"]), item["post_sha"],
                        item["post_size"], item["post_mode"]
                    )
                    if force and current[0] and b"\x00" in current[4][:4096]:
                        current_ok = False
                except (OSError, CheckpointRefusal, ValueError):
                    current_ok = False
                reason = "ready" if valid_pre and after is not None and current_ok else (
                    "snapshot_changed" if not valid_pre or after is None
                    else "changed_since_checkpoint"
                )
                eligible += reason == "ready"
                skipped += reason != "ready"
                planned_paths.append({"path": item["path"], "change": item["change_kind"],
                                      "reason": reason})
                if force and reason == "ready":
                    current_fingerprints[item["path"]] = _fingerprint(current)
            return {"ok": True, "id": group_id, "root": str(root),
                    "eligible": eligible, "skipped": skipped,
                    "excluded": row["excluded"], "paths": planned_paths,
                    **({"current": current_fingerprints} if force else {}),
                    **self._group_coverage(db, group_id, row["excluded"]),
                    "requires_authority": True,
                    "coverage": "scoped_observation_not_command_causality"}

    def diff_group(self, group_id: str, *, max_bytes: int = 65536) -> dict:
        """Bounded, redacted historical preview of covered changes only."""
        max_bytes = min(max(max_bytes, 1), 65536)
        if not self._db.exists():
            return {"ok": False, "reason": "unknown_checkpoint"}
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._group_row(db, group_id)
            if row is None or row["status"] not in {"finished", "restored", "partial"}:
                return {"ok": False, "reason": "unknown_checkpoint"}
            try:
                root, identity = self._group_root(Path(row["root"]))
                if self.scope.roots != (root,) or identity != (
                    row["root_dev"], row["root_ino"]
                ):
                    raise CheckpointRefusal("scope_changed")
            except (OSError, CheckpointRefusal):
                return {"ok": False, "reason": "scope_changed"}
            return self._render_group_diff(db, row, max_bytes)

    def _render_group_diff(self, db: sqlite3.Connection, row: Mapping, max_bytes: int) -> dict:
        from .security.log_redaction import SecretRedactionFilter
        from .security.scanner import PIIScanner

        chunks = []
        for item in self._group_targets(db, row["id"]):
            snap = self.load_snapshot(item["pre_ref"]) if item["pre_ref"] else None
            before = self._blob_bytes(snap.blob_sha, snap.size) if snap else b""
            after = self._blob_bytes(item["post_sha"], item["post_size"])
            if before is None or after is None:
                return {"ok": False, "reason": "snapshot_changed"}
            if len(before) > max_bytes or len(after) > max_bytes:
                chunks.append(f"{item['path']}: diff_too_large\n")
                continue
            try:
                old = before.decode("utf-8")
                new = after.decode("utf-8")
                if "\x00" in old or "\x00" in new:
                    raise UnicodeError
            except UnicodeError:
                chunks.append(f"{item['path']}: binary_change\n")
                continue
            chunks.extend(difflib.unified_diff(
                old.splitlines(keepends=True), new.splitlines(keepends=True),
                fromfile=f"before/{item['path']}", tofile=f"after/{item['path']}",
            ))
            if sum(len(part.encode("utf-8")) for part in chunks) > 4 * max_bytes:
                break
        try:
            redacted = PIIScanner().redact(
                SecretRedactionFilter().redact_text("".join(chunks))
            )
        except Exception:
            return {"ok": False, "reason": "redaction_failed"}
        encoded = redacted.encode("utf-8")
        return {"ok": True, "diff": encoded[:max_bytes].decode("utf-8", errors="ignore"),
                "truncated": len(encoded) > max_bytes,
                "excluded": row["excluded"]}

    def restore_group(self, group_id: str, *,
                      paths: list[str] | tuple[str, ...] | None = None,
                      force: bool = False, expected_current: Mapping[str, object] | None = None,
                      effect_check: Callable[[], bool] | None = None) -> dict:
        """Trusted effect primitive; caller must mediate each intended restore."""
        preview = self.plan_group_restore(group_id, paths=paths, force=force)
        if not preview.get("ok"):
            return preview
        if effect_check is not None and not callable(effect_check):
            return {"ok": False, "reason": "invalid_effect_check"}
        selected_paths = [item["path"] for item in preview["paths"]]
        if force:
            if expected_current is None:
                return {"ok": False, "reason": "expected_current_required"}
            if (type(expected_current) is not dict
                    or set(expected_current) != set(selected_paths)
                    or any(not _valid_expected(value)
                           for value in expected_current.values())
                    or any(list(expected_current[path]) != preview["current"].get(path)
                           for path in selected_paths)):
                return {"ok": False, "reason": "expected_current_mismatch"}
            bound_current = {path: tuple(expected_current[path]) for path in selected_paths}
        elif expected_current is not None:
            return {"ok": False, "reason": "unexpected_current"}
        else:
            bound_current = {}
        return self._recorded_in_skills(
            [root / path for root in self.scope.roots for path in selected_paths],
            lambda: self._restore_group(group_id, paths, selected_paths, force, bound_current, effect_check))

    def _restore_group(self, group_id: str, paths: list[str] | tuple[str, ...] | None,
                       selected_paths: list[str], force: bool, bound_current: Mapping[str, tuple],
                       effect_check: Callable[[], bool] | None) -> dict:
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._group_row(db, group_id)
            if row is None or row["status"] not in {"finished", "partial"}:
                return {"ok": False, "reason": "unknown_checkpoint"}
            root = Path(row["root"])
            identity = row["root_dev"], row["root_ino"]
            try:
                if (self._group_root(root)[1] != identity
                        or self.scope.roots != (root,)):
                    raise CheckpointRefusal("scope_changed")
                protected = self._protected_scope_paths(root)
            except (OSError, CheckpointRefusal) as exc:
                return {"ok": False, "reason": getattr(exc, "reason", "scope_changed")}
            selected, selection_error = self._selected_group_targets(db, group_id, paths)
            if selection_error or [item["path"] for item in selected] != selected_paths:
                return {"ok": False, "reason": selection_error or "selection_changed"}
            skipped = 0
            left_alone: list[dict] = []

            def leave(item: dict, reason: str) -> None:
                nonlocal skipped
                skipped += 1
                if len(left_alone) < MAX_NAMED_SKIPS:
                    left_alone.append({"path": item["path"], "reason": reason})

            candidates: list[tuple[dict, bytes, int, tuple]] = []
            for item in selected:
                target = root / item["path"]
                if any(item["path"] == prefix or item["path"].startswith(prefix + "/")
                       for prefix in protected):
                    if force:
                        return {"ok": False, "reason": "private_scope"}
                    leave(item, "private_scope")
                    continue
                snap = self.load_snapshot(item["pre_ref"]) if item["pre_ref"] else None
                before = self._blob_bytes(snap.blob_sha, snap.size) if snap else b""
                if ((item["pre_existed"] and (snap is None or before is None
                     or snap.path != str(target)))
                        or self._blob_bytes(item["post_sha"], item["post_size"]) is None):
                    if force:
                        return {"ok": False, "reason": "snapshot_changed"}
                    leave(item, "snapshot_changed")
                    continue
                try:
                    if self._group_root(root)[1] != identity:
                        raise CheckpointRefusal("root_changed")
                    if self.scope.resolve(str(target)) != target:
                        raise CheckpointRefusal("scope_changed")
                    with _parent_fd(root, target, identity, create=False) as (parent, name):
                        current = _state(parent, name, max_bytes=(
                            MAX_CAPTURE_BYTES if force else item["post_size"]
                        ), expected_dev=identity[0], single_link=True)
                    expected = (bound_current[item["path"]] if force else
                                (bool(item["post_existed"]), item["post_sha"],
                                 item["post_size"], item["post_mode"]))
                    if current[:4] != expected or (force and current[0]
                                                   and b"\x00" in current[4][:4096]):
                        raise CheckpointRefusal("changed_since_plan" if force
                                                else "changed_since_checkpoint")
                    candidates.append((item, before, snap.mode if snap else 0, current))
                except (OSError, CheckpointRefusal, ValueError) as exc:
                    if force:
                        return {"ok": False, "reason": getattr(exc, "reason", "path_changed")}
                    leave(item, getattr(exc, "reason", "path_changed"))

            prepared: list[tuple[dict, bytes, int, str]] = []
            for item, before, pre_mode, current in candidates:
                target = root / item["path"]
                try:
                    undo = self._take_checkpoint(
                        target, existed=current[0], data=current[4], mode=current[3]
                    )
                    if self._blob_bytes(undo.blob_sha, undo.size) is None:
                        raise CheckpointRefusal("snapshot_changed")
                    db.execute("""UPDATE group_files SET undo_ref=?, restore_status='prepared'
                        WHERE group_id=? AND path=?""", (undo.ref, group_id, item["path"]))
                    prepared.append((item, before, pre_mode, undo.ref))
                except (OSError, CheckpointRefusal, sqlite3.Error) as exc:
                    if force:
                        db.rollback()
                        return {"ok": False, "reason": getattr(exc, "reason", "snapshot_changed")}
                    leave(item, getattr(exc, "reason", "snapshot_changed"))
            undo_group_id = secrets.token_hex(16) if prepared else None
            if prepared:
                db.execute("""UPDATE groups SET status='restore_incomplete',
                    undo_group_id=? WHERE id=?""", (undo_group_id, group_id))
                db.commit()
            restored = 0
            undo_refs: list[str] = []

            def close_partial(reason: str) -> dict:
                db.execute("""UPDATE group_files SET restore_status='skipped'
                    WHERE group_id=? AND restore_status='prepared'""", (group_id,))
                coverage = self._group_coverage(db, group_id, row["excluded"])
                db.execute("UPDATE groups SET status='partial' WHERE id=?", (group_id,))
                db.commit()
                return {"ok": False, "reason": reason, "status": "partial",
                        "restored": restored, "skipped": skipped, "skipped_paths": left_alone,
                        "excluded": row["excluded"], **coverage,
                        "undo_group_id": undo_group_id,
                        "undo_snapshot_refs": undo_refs}

            for item, before, pre_mode, undo_ref in prepared:
                target = root / item["path"]
                physical_started = False
                try:
                    if self._group_root(root)[1] != identity:
                        raise CheckpointRefusal("root_changed")
                    if any(item["path"] == prefix or item["path"].startswith(prefix + "/")
                           for prefix in self._protected_scope_paths(root)):
                        raise CheckpointRefusal("private_scope")
                    if self.scope.resolve(str(target)) != target:
                        raise CheckpointRefusal("scope_changed")
                    with _parent_fd(root, target, identity, create=False) as (parent, name):
                        current = _state(parent, name, max_bytes=(
                            MAX_CAPTURE_BYTES if force else item["post_size"]
                        ), expected_dev=identity[0], single_link=True)
                        expected = (bound_current[item["path"]] if force else
                                    (bool(item["post_existed"]), item["post_sha"],
                                     item["post_size"], item["post_mode"]))
                        if current[:4] != expected or (force and current[0]
                                                       and b"\x00" in current[4][:4096]):
                            raise CheckpointRefusal("changed_since_plan" if force
                                                    else "changed_since_checkpoint")
                        will_effect = bool(item["pre_existed"] or current[0])
                        if will_effect and effect_check is not None:
                            try:
                                permitted = effect_check()
                            except Exception:
                                permitted = False
                            if permitted is not True:
                                raise CheckpointRefusal("effect_check_failed")
                        if item["pre_existed"]:
                            physical_started = True
                            _replace(parent, name, before, pre_mode or _DEFAULT_FILE_MODE)
                        elif current[0]:
                            physical_started = True
                            _unlink_in_parent(parent, name)
                    db.execute("""UPDATE group_files SET restore_status='restored'
                        WHERE group_id=? AND path=?""", (group_id, item["path"]))
                    db.commit()
                    restored += 1
                    undo_refs.append(undo_ref)
                except (OSError, CheckpointRefusal, ValueError, sqlite3.Error) as exc:
                    if not physical_started:
                        leave(item, getattr(exc, "reason", "path_changed"))
                        return close_partial(getattr(exc, "reason", "path_changed"))
                    return {"ok": False, "reason": "effect_state_incomplete",
                            "restored": restored, "skipped": skipped + 1,
                            "undo_group_id": undo_group_id,
                            "undo_snapshot_refs": undo_refs}
            coverage = self._group_coverage(db, group_id, row["excluded"])
            status = "restored" if coverage["complete"] else "partial"
            db.execute("UPDATE groups SET status=? WHERE id=?", (status, group_id))
            db.commit()
            return {"ok": True, "status": status, "restored": restored,
                    "skipped": skipped, "skipped_paths": left_alone, "excluded": row["excluded"], **coverage,
                    "undo_group_id": undo_group_id,
                    "undo_snapshot_refs": undo_refs}

    def prune_groups(self, group_ids: list[str], *, dry_run: bool = True) -> dict:
        """Internal irreversible maintenance primitive; no owner route here."""
        ids = sorted({item for item in group_ids if isinstance(item, str)
                      and len(item) == 32 and all(c in "0123456789abcdef" for c in item)})[:500]
        if not self._db.exists():
            return {"removed_groups": 0, "reclaimed_bytes": 0}
        with _locked(self.snapshots.directory), self._connection() as db:
            found = [item for item in ids if self._group_row(db, item)]
            if not dry_run:
                db.executemany("DELETE FROM group_files WHERE group_id=?", [(i,) for i in found])
                db.executemany("DELETE FROM group_exclusions WHERE group_id=?",
                               [(i,) for i in found])
                db.executemany("DELETE FROM group_runs WHERE group_id=?", [(i,) for i in found])
                db.executemany("DELETE FROM groups WHERE id=?", [(i,) for i in found])
                db.commit()
        gc = self.prune([], dry_run=dry_run, _exclude_groups=set(found) if dry_run else None)
        return {"removed_groups": len(found),
                "reclaimed_bytes": gc["reclaimed_bytes"],
                "would_reclaim_bytes": gc.get("would_reclaim_bytes", 0)}

    def capture_preimage(self, target: Path, root: Path, *, op: str) -> CapturedPreimage:
        """Capture a bounded preimage through a no-follow scoped descriptor."""
        with _locked(self.snapshots.directory):
            if is_reparse_or_link(root):
                raise CheckpointRefusal("path_changed")
            root_info = os.stat(root, follow_symlinks=False)
            identity = stat_file_ids(root_info)
            if not stat.S_ISDIR(root_info.st_mode) or self.scope.resolve(str(target)) != target:
                raise CheckpointRefusal("path_changed")
            try:
                with _parent_fd(root, target, identity, create=False) as (parent, name):
                    try:
                        existed, _, _, mode, data = _state(parent, name,
                                                            max_bytes=MAX_CAPTURE_BYTES)
                    except CheckpointRefusal as exc:
                        if exc.reason == "changed_since_checkpoint":
                            raise CheckpointRefusal("checkpoint_too_large") from exc
                        raise
            except CheckpointRefusal as exc:
                if exc.reason != "path_changed" or target.exists() or is_reparse_or_link(target):
                    raise
                # An absent nested parent is okay for a *future* write; the
                # physical apply creates it through no-follow dirfds later.
                existed, mode, data = False, 0, b""
            if op == "delete" and not existed:
                raise CheckpointRefusal("not_found")
            snap = self.snapshots.take_captured(target, existed=existed, data=data, mode=mode)
            return CapturedPreimage(snap, *identity)

    def apply_mutation(self, target: Path, root: Path, snap: Snapshot,
                       op: str, data: bytes, *, expected_root: tuple[int | str, int | str],
                       tool_turn: str | None = None,
                       verification: list[bool] | None = None,
                       observed: Callable[[str], object] | None = None) -> int:
        """Prepare durably, compare exact preimage, then perform one physical effect."""
        with _locked(self.snapshots.directory), self._connection() as db:
            if is_reparse_or_link(root):
                raise CheckpointRefusal("root_changed")
            root_info = os.stat(root, follow_symlinks=False)
            if not stat.S_ISDIR(root_info.st_mode):
                raise CheckpointRefusal("root_changed")
            identity = stat_file_ids(root_info)
            if identity != expected_root:
                raise CheckpointRefusal("root_changed")
            if self.scope.resolve(str(target)) != target:
                raise CheckpointRefusal("path_changed")
            expected = self._legacy_blob_bytes(snap.blob_sha, snap.size)
            if (expected is None or snap.path != str(target) or len(expected) != snap.size
                    or self._legacy_load_snapshot(snap.ref) != snap):
                raise CheckpointRefusal("snapshot_changed")
            # FileTools captured this generic undo before authorization. Import
            # only on this authorized, serialized effect path, preserving its ref.
            owned = self._take_checkpoint(target, existed=snap.existed, data=expected,
                                          mode=snap.mode, now=snap.created_at)
            if owned.ref != snap.ref:
                raise CheckpointRefusal("snapshot_changed")
            post_sha = self._put_blob(data if op == "write" else b"")
            cursor = db.execute("""INSERT INTO entries
                (path, root, root_dev, root_ino, op, pre_ref, status,
                 source_kind, tool_turn, created_at, branch, tree_mark)
                VALUES (?, ?, ?, ?, ?, ?, 'prepared', 'file_tools', ?, ?, ?, ?)""",
                (str(target), str(root), *identity, op, snap.ref,
                 tool_turn if isinstance(tool_turn, str) and len(tool_turn) <= 128 else None,
                 time.time(), *_checkout_label(root)))
            entry_id = int(cursor.lastrowid)
            db.commit()
            effect_started = False
            try:
                # Durable checkpoint I/O may outlive the authority checked at
                # entry. Recheck before creating directories and again at the
                # actual byte mutation, including a parked worker's live scope.
                if self.scope.resolve(str(target)) != target:
                    raise CheckpointRefusal("path_changed")
                with _parent_fd(root, target, identity, create=op == "write") as (parent, name):
                    try:
                        exists, sha, size, mode, _ = _state(parent, name,
                                                           max_bytes=snap.size)
                    except CheckpointRefusal as exc:
                        if exc.reason == "changed_since_checkpoint":
                            raise CheckpointRefusal("changed_since_snapshot") from exc
                        raise
                    if (exists, sha, size, mode) != (
                        snap.existed, snap.blob_sha, snap.size, snap.mode
                    ):
                        raise CheckpointRefusal("changed_since_snapshot")
                    if self.scope.resolve(str(target)) != target:
                        raise CheckpointRefusal("path_changed")
                    effect_started = True
                    target_mode = snap.mode if snap.existed else _DEFAULT_FILE_MODE
                    if op == "delete":
                        _unlink_in_parent(parent, name)
                    else:
                        _replace(parent, name, data, target_mode)
                    # Read back through the same validated no-follow parent fd,
                    # before leaving the effect boundary or scrubbing a result.
                    verified = False
                    try:
                        after_exists, after_sha, after_size, after_mode, _ = _state(
                            parent, name, max_bytes=len(data) if op == 'write' else 0,
                            expected_dev=identity[0], single_link=True)
                        verified = (not after_exists if op == 'delete' else
                                    (after_exists and after_sha == _sha(data)
                                     and after_size == len(data)
                                     and after_mode == target_mode))
                    except (OSError, CheckpointRefusal):
                        pass
                    if verification is not None:
                        verification.append(verified)
                    db.execute("""UPDATE entries SET status='applied', post_existed=?,
                        post_sha=?, post_size=?, post_mode=? WHERE id=?""",
                        (int(op == "write"), post_sha,
                         len(data) if op == "write" else 0,
                         target_mode if op == "write" else 0,
                         entry_id))
                    db.commit()
                    if observed is not None:
                        observed('verified' if verified else 'applied_unverified')
                    try:
                        self._join_turn(db, entry_id)
                        db.commit()
                    except Exception:
                        # The change stands and has its own checkpoint; only the turn's is missing.
                        db.rollback()
                        logger.warning("a file change could not join the checkpoint of its turn", exc_info=True)
            except BaseException as exc:
                # A crash or uncertain effect leaves the durable prepared row visible.
                if effect_started:
                    if observed is not None:
                        observed('unknown')
                    raise CheckpointRefusal("effect_state_incomplete") from exc
                raise
            return entry_id

    def _row(self, db: sqlite3.Connection, entry_id: int) -> dict | None:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
        return dict(row) if row else None

    def _valid_scope(self, row: dict) -> bool:
        try:
            target = self.scope.resolve(row["path"])
            root = self.scope.root_for(target)
            if is_reparse_or_link(Path(row["root"])):
                return False
            info = os.stat(row["root"], follow_symlinks=False)
            return (str(target) == row["path"] and str(root) == row["root"]
                    and stat.S_ISDIR(info.st_mode)
                    and stat_file_ids(info) == (row["root_dev"], row["root_ino"]))
        except (OSError, ValueError):
            return False

    def list_entries(self, *, path: str | None = None, limit: int = 100) -> list[dict]:
        limit = min(max(limit, 0), 500)
        if not self._db.exists():
            return []
        if path is not None:
            try:
                path = str(self.scope.resolve(path))
            except ValueError:
                return []
        with _locked(self.snapshots.directory), self._connection() as db:
            db.row_factory = sqlite3.Row
            if path is None:
                rows = db.execute("SELECT * FROM entries ORDER BY id DESC LIMIT ?", (limit,))
            else:
                rows = db.execute("SELECT * FROM entries WHERE path=? ORDER BY id DESC LIMIT ?",
                                  (path, limit))
            return [dict(row) for row in rows if self._valid_scope(dict(row))]

    def status(self) -> dict:
        """Storage status only; no authority or parity claim is implied."""
        if not self._db.exists():
            return {"entries": 0, "incomplete": 0}
        with _locked(self.snapshots.directory), self._connection() as db:
            rows = db.execute("SELECT status, COUNT(*) FROM entries GROUP BY status").fetchall()
            counts = dict(rows)
            return {"entries": sum(counts.values()),
                    "incomplete": counts.get("prepared", 0)
                    + counts.get("restore_incomplete", 0)}

    def plan_restore(self, entry_id: int, *, force: bool = False) -> dict:
        """Read-only currentness preview for a future mediated restore caller."""
        if type(force) is not bool:
            return {"ok": False, "reason": "invalid_force"}
        if not self._db.exists():
            return {"ok": False, "reason": "unknown_checkpoint"}
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._row(db, entry_id)
            if row is None or row["status"] != "applied":
                return {"ok": False, "reason": "unknown_checkpoint"}
            if not self._valid_scope(row):
                return {"ok": False, "reason": "scope_changed"}
            snap = self.load_snapshot(row["pre_ref"])
            if (snap is None or snap.path != row["path"]
                    or self._blob_bytes(snap.blob_sha, snap.size) is None):
                return {"ok": False, "reason": "snapshot_changed"}
            try:
                with _parent_fd(Path(row["root"]), Path(row["path"]),
                                (row["root_dev"], row["root_ino"]), create=False) as (parent, name):
                    exists, sha, size, mode, data = _state(
                        parent, name, max_bytes=(MAX_CAPTURE_BYTES if force else row["post_size"]),
                        expected_dev=row["root_dev"], single_link=True,
                    )
            except CheckpointRefusal as exc:
                return {"ok": False, "reason": exc.reason}
            except OSError:
                return {"ok": False, "reason": "path_changed"}
            if not force and (exists, sha, size, mode) != (
                bool(row["post_existed"]), row["post_sha"],
                row["post_size"], row["post_mode"]
            ):
                return {"ok": False, "reason": "changed_since_checkpoint"}
            if force and exists and b"\x00" in data[:4096]:
                return {"ok": False, "reason": "binary_current_excluded"}
            return {"ok": True, "path": row["path"], "op": row["op"],
                    "pre_ref": row["pre_ref"], "post_sha": row["post_sha"],
                    **({"current": [exists, sha, size, mode]} if force else {}),
                    "requires_authority": True}

    def diff(self, entry_id: int, *, max_bytes: int = 65536) -> dict:
        max_bytes = min(max(max_bytes, 1), 65536)
        if not self._db.exists():
            return {"ok": False, "reason": "unknown_checkpoint"}
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._row(db, entry_id)
            if row is None or not self._valid_scope(row) or row["status"] != "applied":
                return {"ok": False, "reason": "unknown_checkpoint"}
            snap = self.load_snapshot(row["pre_ref"])
            if snap is None or snap.path != row["path"]:
                return {"ok": False, "reason": "snapshot_changed"}
            before = self._blob_bytes(snap.blob_sha, snap.size)
            after = self._blob_bytes(row["post_sha"], row["post_size"])
            if before is None or after is None or _sha(after) != row["post_sha"]:
                return {"ok": False, "reason": "snapshot_changed"}
            if len(before) > max_bytes or len(after) > max_bytes:
                return {"ok": True, "binary": True, "reason": "diff_too_large",
                        "before_sha": snap.blob_sha, "post_sha": row["post_sha"]}
            try:
                before_text = before.decode("utf-8")
                after_text = after.decode("utf-8")
                if "\x00" in before_text or "\x00" in after_text:
                    raise UnicodeError
            except UnicodeError:
                return {"ok": True, "binary": True,
                        "before_sha": snap.blob_sha, "post_sha": row["post_sha"]}
            lines = difflib.unified_diff(before_text.splitlines(keepends=True),
                after_text.splitlines(keepends=True), fromfile="before", tofile="after")
            from .security.log_redaction import SecretRedactionFilter
            from .security.scanner import PIIScanner

            try:
                redacted = PIIScanner().redact(
                    SecretRedactionFilter().redact_text("".join(lines))
                )
            except Exception:
                return {"ok": False, "reason": "redaction_failed"}
            encoded = redacted.encode("utf-8")
            return {"ok": True, "binary": False,
                    "diff": encoded[:max_bytes].decode("utf-8", errors="ignore"),
                    "truncated": len(encoded) > max_bytes}

    def restore(self, entry_id: int, *, force: bool = False,
                expected_current: tuple | list | None = None,
                effect_check: Callable[[], bool] | None = None) -> dict:
        """Trusted primitive only; authority must be enforced by a future caller."""
        if type(force) is not bool:
            return {"ok": False, "reason": "invalid_force"}
        if effect_check is not None and not callable(effect_check):
            return {"ok": False, "reason": "invalid_effect_check"}
        if force and expected_current is None:
            return {"ok": False, "reason": "expected_current_required"}
        if force and not _valid_expected(expected_current):
            return {"ok": False, "reason": "expected_current_mismatch"}
        if not force and expected_current is not None:
            return {"ok": False, "reason": "unexpected_current"}
        bound_current = tuple(expected_current) if force else None
        if not self._db.exists():
            return {"ok": False, "reason": "unknown_checkpoint"}
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._row(db, entry_id)
        return self._recorded_in_skills(
            [] if row is None else [row["path"]],
            lambda: self._restore(entry_id, force, bound_current, effect_check))

    @staticmethod
    def _recorded_in_skills(paths: list, effect: Callable[[], dict]) -> dict:
        """*effect*, with the skills that *paths* lie in recorded around it (H346). Entered
        before the store's lock: a writer that waits for a skill never holds it."""
        from .skills.mutation_ledger import SkillLedgerError, file_changes

        with contextlib.ExitStack() as record:
            try:
                record.enter_context(file_changes(paths, "rollback", actor="owner"))
            except SkillLedgerError as exc:
                logger.warning("a rollback of skill files was refused: they could not be recorded (%s)", exc.reason)
                return {"ok": False, "reason": "ledger_unavailable"}
            result = effect()
        from .codeintel.lsp.manager import disk_changed

        disk_changed([Path(path) for path in paths])            # H597: also after a restore that stopped halfway
        return result

    def _restore(self, entry_id: int, force: bool, bound_current: tuple | None,
                 effect_check: Callable[[], bool] | None) -> dict:
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._row(db, entry_id)
            if row is None or row["status"] != "applied":
                return {"ok": False, "reason": "unknown_checkpoint"}
            if not self._valid_scope(row):
                return {"ok": False, "reason": "scope_changed"}
            snap = self.load_snapshot(row["pre_ref"])
            if snap is None or snap.path != row["path"]:
                return {"ok": False, "reason": "snapshot_changed"}
            before = self._blob_bytes(snap.blob_sha, snap.size)
            if before is None or len(before) != snap.size:
                return {"ok": False, "reason": "snapshot_changed"}
            root, target = Path(row["root"]), Path(row["path"])
            identity = row["root_dev"], row["root_ino"]
            armed = False
            try:
                with _parent_fd(root, target, identity, create=False) as (parent, name):
                    exists, sha, size, mode, current_data = _state(
                        parent, name, max_bytes=(MAX_CAPTURE_BYTES if force else row["post_size"]),
                        expected_dev=identity[0], single_link=True,
                    )
                    expected = (bound_current if force else
                                (bool(row["post_existed"]), row["post_sha"],
                                 row["post_size"], row["post_mode"]))
                    if (exists, sha, size, mode) != expected:
                        return {"ok": False, "reason": "changed_since_plan" if force
                                else "changed_since_checkpoint"}
                    if force and exists and b"\x00" in current_data[:4096]:
                        return {"ok": False, "reason": "binary_current_excluded"}
                    undo = self._take_checkpoint(
                        target, existed=exists, data=current_data, mode=mode
                    )
                    if self._blob_bytes(undo.blob_sha, undo.size) is None:
                        return {"ok": False, "reason": "snapshot_changed"}
                    # Mark uncertainty *before* actuation, then close it after fsync.
                    db.execute("UPDATE entries SET status='restore_incomplete', undo_ref=? WHERE id=?",
                               (undo.ref, entry_id))
                    db.commit()
                    armed = True
                    if (snap.existed or exists) and effect_check is not None:
                        try:
                            permitted = effect_check()
                        except Exception:
                            permitted = False
                        if permitted is not True:
                            db.execute("UPDATE entries SET status='applied' WHERE id=?",
                                       (entry_id,))
                            db.commit()
                            return {"ok": False, "reason": "effect_check_failed"}
                    if snap.existed:
                        _replace(parent, name, before, snap.mode or _DEFAULT_FILE_MODE)
                    elif exists:
                        _unlink_in_parent(parent, name)
                    db.execute("UPDATE entries SET status='restored' WHERE id=?", (entry_id,))
                    db.commit()
                    return {"ok": True, "undo_snapshot_ref": undo.ref}
            except CheckpointRefusal as exc:
                return {"ok": False, "reason": "effect_state_incomplete" if armed else exc.reason}
            except sqlite3.Error:
                return {"ok": False, "reason": "effect_state_incomplete" if armed
                        else "history_store_invalid"}
            except OSError:
                return {"ok": False, "reason": "effect_state_incomplete" if armed else "path_changed"}

    def prune(self, entry_ids: list[int], *, dry_run: bool = True,
              _exclude_groups: set[str] | None = None) -> dict:
        """Internal maintenance primitive; never exposed without irreversible approval."""
        if not self._db.exists():
            return {"removed_entries": 0, "reclaimed_bytes": 0}
        ids = sorted({value for value in entry_ids if type(value) is int and value > 0})[:500]
        with _locked(self.snapshots.directory), self._connection() as db:
            found = [value for value in ids if (row := self._row(db, value)) and self._valid_scope(row)]
            if not dry_run:
                db.executemany("DELETE FROM entries WHERE id=?", [(value,) for value in found])
                db.commit()
            # Every generic take now uses the same lock. An invalid/unreadable
            # record makes ownership ambiguous, so retain every blob in that case.
            protected: set[str] = set()
            for record in self.snapshots.directory.glob("*.json"):
                if is_reparse_or_link(record):
                    return {"removed_entries": len(found), "reclaimed_bytes": 0,
                            "blob_gc": "retained_ambiguous_record"}
                snap = self.snapshots.load(record.stem)
                if snap is None:
                    return {"removed_entries": len(found), "reclaimed_bytes": 0,
                            "blob_gc": "retained_ambiguous_record"}
                protected.add(snap.blob_sha)
            for row_id, sha in db.execute(
                "SELECT id, post_sha FROM entries WHERE post_sha IS NOT NULL"
            ):
                if not dry_run or row_id not in found:
                    protected.add(sha)
            for group_id, sha in db.execute(
                "SELECT group_id, post_sha FROM group_files WHERE post_sha IS NOT NULL"
            ):
                if not _exclude_groups or group_id not in _exclude_groups:
                    protected.add(sha)
            reclaimable = []
            for blob in (self.snapshots.directory / "blobs").glob("*"):
                if (len(blob.name) == 64
                    and all(c in "0123456789abcdef" for c in blob.name)
                    and blob.name not in protected and blob.is_file()
                    and not is_reparse_or_link(blob)):
                    reclaimable.append(blob)
            reclaimed = sum(blob.stat().st_size for blob in reclaimable)
            if not dry_run:
                for blob in reclaimable:
                    blob.unlink()
            return {"removed_entries": len(found),
                    "reclaimed_bytes": reclaimed if not dry_run else 0,
                    "would_reclaim_bytes": reclaimed if dry_run else 0}
