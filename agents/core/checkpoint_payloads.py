"""Bounded, owner-private H011 payloads beside the generic SnapshotStore.

This is storage only. A ref, inventory row or successful write supplies no restore,
GC, owner, queue or kernel authority. Existing generic snapshot bytes are untouched.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .checkpoint_windows_write import (
    WinStat,
    close_handle,
    fstat_handle,
    listdir_handle,
    open_dir_child,
    open_dir_path,
    stat_child,
    verify_private_handle,
    win_install_payload_file,
    win_read_payload_file,
    win_rename_at,
    win_rmdir_at,
    win_unlink_at,
)
from .file_checkpoint_history import HISTORY_SUPPORTED, MAX_CAPTURE_BYTES, _locked
from .file_tools import Snapshot, SnapshotStore
from .security.store_seal import SealUnavailable, open_file, seal_file

MAX_METADATA_BYTES = 64 * 1024
MAX_INVENTORY_ASSETS = 100_000
MAX_INVENTORY_READ_BYTES = 512 * 1024 * 1024
_NAMESPACE = "checkpoint_payloads-v1"
_MARKER = b'{"domain":"nerva.checkpoint.payloads","version":1}\n'
_RECORD_KEYS = frozenset({"path", "existed", "blob_sha", "size", "mode", "created_at"})
_OPEN_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_OPEN_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class PayloadRefusal(Exception):
    """The owned namespace, requested bytes or their physical identity are untrusted."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# The empty blob's bytes are known without a stored copy. A finished group recorded a
# created-then-deleted file with this hash and never stored it (main did too), and one
# such row made the whole inventory incomplete, refusing every restore, diff and
# maintenance call (review of #1321).
EMPTY_BLOB_SHA = _sha(b"")


def _ref(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value
    )


def _identity(info: os.stat_result | WinStat) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _fingerprint(info: os.stat_result | WinStat) -> dict:
    return {"dev": info.st_dev, "ino": info.st_ino, "size": info.st_size,
            "mode": stat.S_IMODE(info.st_mode), "nlink": info.st_nlink,
            "uid": info.st_uid, "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns}


def _require_supported() -> None:
    if not HISTORY_SUPPORTED or (sys.platform != "win32" and not hasattr(os, "O_NOFOLLOW")):
        raise PayloadRefusal("unsupported_platform")


def _close_fd(fd: int | None) -> None:
    if fd is not None:
        if sys.platform == "win32":
            close_handle(fd)
        else:
            os.close(fd)


def _fstat_fd(fd: int) -> os.stat_result | WinStat:
    return fstat_handle(fd) if sys.platform == "win32" else os.fstat(fd)


def _listdir_fd(fd: int) -> list[str]:
    return listdir_handle(fd) if sys.platform == "win32" else os.listdir(fd)


def _stat_in_dir(parent: int, name: str) -> os.stat_result | WinStat:
    if sys.platform == "win32":
        return stat_child(parent, name)
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _rename_at(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
    if sys.platform == "win32":
        win_rename_at(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, replace=False)
    else:
        os.rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)


def _unlink_at(name: str, *, dir_fd: int) -> None:
    if sys.platform == "win32":
        win_unlink_at(name, dir_fd=dir_fd)
    else:
        os.unlink(name, dir_fd=dir_fd)


def _rmdir_at(name: str, *, dir_fd: int) -> None:
    if sys.platform == "win32":
        win_rmdir_at(name, dir_fd=dir_fd)
    else:
        os.rmdir(name, dir_fd=dir_fd)


def _dir_info(fd: int, *, private: bool, owned: bool = True) -> os.stat_result | WinStat:
    info = _fstat_fd(fd)
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "is_reparse", False)
            or (sys.platform != "win32" and private and (info.st_mode & 0o077))
            or (owned and hasattr(os, "geteuid") and info.st_uid != os.geteuid())):
        raise PayloadRefusal("directory_invalid")
    if sys.platform == "win32" and private:
        # Windows has no mode bits or euid: the owner and the protected DACL are the
        # privacy fence. A directory that inherited a shared parent's ACL is refused.
        try:
            verify_private_handle(fd)
        except OSError as exc:
            raise PayloadRefusal("directory_invalid") from exc
    return info


def _open_path(path: Path, *, create: bool) -> int | None:
    """Walk from / with dirfds so even ancestors cannot redirect via symlinks."""
    _require_supported()
    if sys.platform == "win32":
        if (not path.is_absolute() or str(path) != os.path.normpath(str(path))
                or not path.drive or path == Path(path.drive.upper() + "\\")):
            raise PayloadRefusal("invalid_store_path")
        if any(part in {"", ".", ".."} for part in path.parts[1:]):
            raise PayloadRefusal("invalid_store_path")
        try:
            fd = open_dir_path(path, create=create)
        except OSError as exc:
            raise PayloadRefusal("directory_invalid") from exc
        if fd is None:
            return None
        try:
            _dir_info(fd, private=False)
            return fd
        except BaseException:
            _close_fd(fd)
            raise
    if not path.is_absolute() or str(path) != os.path.normpath(str(path)) or path == Path("/"):
        raise PayloadRefusal("invalid_store_path")
    try:
        fd = os.open("/", _OPEN_DIR)
    except OSError as exc:
        raise PayloadRefusal("directory_invalid") from exc
    try:
        for part in path.parts[1:]:
            if part in {"", ".", ".."}:
                raise PayloadRefusal("invalid_store_path")
            try:
                next_fd = os.open(part, _OPEN_DIR, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    return None
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
                next_fd = os.open(part, _OPEN_DIR, dir_fd=fd)
            try:
                _dir_info(next_fd, private=False, owned=False)
            except BaseException:
                os.close(next_fd)
                raise
            os.close(fd)
            fd = next_fd
        _dir_info(fd, private=False)
        return fd
    except (OSError, NotImplementedError) as exc:
        os.close(fd)
        raise PayloadRefusal("directory_invalid") from exc
    except BaseException:
        os.close(fd)
        raise


def _open_child(parent: int, name: str, *, create: bool, private: bool) -> int | None:
    if sys.platform == "win32":
        try:
            fd = open_dir_child(parent, name, create=create, private=private)
        except OSError as exc:
            raise PayloadRefusal("directory_invalid") from exc
        if fd is None:
            return None
        try:
            _dir_info(fd, private=private)
            return fd
        except BaseException:
            _close_fd(fd)
            raise
    try:
        fd = os.open(name, _OPEN_DIR, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            return None
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
        try:
            fd = os.open(name, _OPEN_DIR, dir_fd=parent)
        except OSError as exc:
            raise PayloadRefusal("directory_invalid") from exc
    except OSError as exc:
        raise PayloadRefusal("directory_invalid") from exc
    try:
        _dir_info(fd, private=private)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_file(parent: int, name: str, *, cap: int) -> tuple[bytes, os.stat_result | WinStat] | None:
    if sys.platform == "win32":
        return win_read_payload_file(
            parent, name, cap=cap, fingerprint_fn=_fingerprint, refusal_cls=PayloadRefusal
        )
    try:
        fd = os.open(name, _OPEN_FILE, dir_fd=parent)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PayloadRefusal("asset_invalid") from exc
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or (before.st_mode & 0o077)
                or (hasattr(os, "geteuid") and before.st_uid != os.geteuid())):
            raise PayloadRefusal("asset_invalid")
        if before.st_size > cap or before.st_size < 0:
            raise PayloadRefusal("asset_too_large")
        chunks = []
        remaining = before.st_size + 1
        while remaining:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        if (len(data) != before.st_size or _fingerprint(before) != _fingerprint(after)):
            raise PayloadRefusal("asset_changed")
        return data, after
    except OSError as exc:
        raise PayloadRefusal("asset_invalid") from exc
    finally:
        os.close(fd)


def _install(parent: int, name: str, data: bytes, *, cap: int) -> os.stat_result | WinStat:
    if sys.platform == "win32":
        return win_install_payload_file(
            parent, name, data, cap=cap, fingerprint_fn=_fingerprint, refusal_cls=PayloadRefusal
        )
    if len(data) > cap:
        raise PayloadRefusal("asset_too_large")
    previous = _read_file(parent, name, cap=cap)
    if previous is not None:
        if previous[0] != data:
            raise PayloadRefusal("asset_conflict")
        return previous[1]
    temporary = ".nerva-payload-" + secrets.token_hex(16)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=parent)
    except OSError as exc:
        raise PayloadRefusal("asset_write_failed") from exc
    try:
        try:
            os.fchmod(fd, 0o600)
            written = 0
            while written < len(data):
                count = os.write(fd, data[written:])
                if count <= 0:
                    raise PayloadRefusal("asset_write_failed")
                written += count
            os.fsync(fd)
        finally:
            os.close(fd)
        # A non-cooperating writer may race; verify the final exact bytes below.
        with contextlib.suppress(FileExistsError):
            os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent,
                    follow_symlinks=False)
        os.fsync(parent)
    except OSError as exc:
        raise PayloadRefusal("asset_write_failed") from exc
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)
        os.fsync(parent)
    installed = _read_file(parent, name, cap=cap)
    if installed is None or installed[0] != data:
        raise PayloadRefusal("asset_conflict")
    return installed[1]


def _read_blob(parent: int, sha: str) -> tuple[bytes, os.stat_result | WinStat] | None:
    """The file bytes a blob stands for. H495: a copy that holds a credential is encrypted."""
    found = _read_file(parent, sha, cap=MAX_CAPTURE_BYTES)
    return None if found is None else (open_file(found[0]), found[1])


def _install_blob(parent: int, sha: str, data: bytes) -> None:
    if len(data) > MAX_CAPTURE_BYTES:
        raise PayloadRefusal("asset_too_large")
    found = _read_blob(parent, sha)
    if found is None:
        try:
            _install(parent, sha, seal_file(data, cap=MAX_CAPTURE_BYTES), cap=MAX_CAPTURE_BYTES)
            return
        except SealUnavailable as exc:
            raise PayloadRefusal("asset_write_failed") from exc
        except PayloadRefusal:
            found = _read_blob(parent, sha)     # another writer's ciphertext of the same bytes
            if found is None or found[0] != data:
                raise
    if found[0] != data:
        raise PayloadRefusal("asset_conflict")


class CheckpointPayloadStore:
    """Versioned content-addressed payloads, never generic undo refs."""

    def __init__(self, snapshots: SnapshotStore) -> None:
        if type(snapshots) is not SnapshotStore:
            raise PayloadRefusal("invalid_store")
        self.snapshots = snapshots
        self.directory = snapshots.directory / _NAMESPACE
        self._pinned: dict[str, tuple[int, int]] = {}

    def _pin(self, key: str, fd: int) -> None:
        identity = _identity(_dir_info(fd, private=key != "generic"))
        previous = self._pinned.setdefault(key, identity)
        if previous != identity:
            raise PayloadRefusal("directory_changed")

    @contextlib.contextmanager
    def _owned(self, generic: int, *, create: bool) -> Iterator[tuple[int, int, int] | None]:
        namespace = records = blobs = None
        try:
            namespace = _open_child(generic, _NAMESPACE, create=create, private=True)
            if namespace is None:
                yield None
                return
            self._pin("namespace", namespace)
            names = set(_listdir_fd(namespace))
            if "format.json" not in names:
                if not create or names:
                    raise PayloadRefusal("marker_missing")
                _install(namespace, "format.json", _MARKER, cap=MAX_METADATA_BYTES)
                names.add("format.json")
            marker = _read_file(namespace, "format.json", cap=MAX_METADATA_BYTES)
            if marker is None or marker[0] != _MARKER:
                raise PayloadRefusal("marker_invalid")
            if names - {"format.json", "records", "blobs"}:
                raise PayloadRefusal("namespace_unknown_content")
            records = _open_child(namespace, "records", create=create, private=True)
            blobs = _open_child(namespace, "blobs", create=create, private=True)
            if records is None or blobs is None:
                raise PayloadRefusal("namespace_incomplete")
            self._pin("records", records)
            self._pin("blobs", blobs)
            yield namespace, records, blobs
        except OSError as exc:
            raise PayloadRefusal("namespace_invalid") from exc
        finally:
            for fd in (blobs, records, namespace):
                _close_fd(fd)

    @contextlib.contextmanager
    def _read(self) -> Iterator[tuple[int, int, int, int] | None]:
        generic = _open_path(self.snapshots.directory, create=False)
        if generic is None:
            yield None
            return
        try:
            self._pin("generic", generic)
            with self._owned(generic, create=False) as child:
                yield (generic, *child) if child is not None else None
                if child is not None:
                    self._check_paths()
        finally:
            _close_fd(generic)

    @contextlib.contextmanager
    def _write(self) -> Iterator[tuple[int, int, int, int]]:
        generic = _open_path(self.snapshots.directory, create=True)
        if generic is None:
            raise PayloadRefusal("directory_changed")
        try:
            self._pin("generic", generic)
            original = _identity(_fstat_fd(generic))
        finally:
            _close_fd(generic)
        # _locked is the existing index/journal lock. Its own path-based open has a
        # precheck-to-acquisition race; no owned asset uses that path after locking.
        with _locked(self.snapshots.directory):
            generic = _open_path(self.snapshots.directory, create=False)
            if generic is None:
                raise PayloadRefusal("directory_changed")
            try:
                if _identity(_fstat_fd(generic)) != original:
                    raise PayloadRefusal("directory_changed")
                self._pin("generic", generic)
                with self._owned(generic, create=True) as child:
                    if child is None:
                        raise PayloadRefusal("directory_changed")
                    self._check_paths()
                    yield generic, *child
                    self._check_paths()
            finally:
                _close_fd(generic)

    def _check_paths(self) -> None:
        generic = _open_path(self.snapshots.directory, create=False)
        if generic is None:
            raise PayloadRefusal("directory_changed")
        try:
            self._pin("generic", generic)
            namespace = _open_child(generic, _NAMESPACE, create=False, private=True)
            if namespace is None:
                raise PayloadRefusal("directory_changed")
            try:
                self._pin("namespace", namespace)
                marker = _read_file(namespace, "format.json", cap=MAX_METADATA_BYTES)
                if marker is None or marker[0] != _MARKER:
                    raise PayloadRefusal("marker_invalid")
                if set(_listdir_fd(namespace)) != {"format.json", "records", "blobs"}:
                    raise PayloadRefusal("namespace_unknown_content")
                for name in ("records", "blobs"):
                    child = _open_child(namespace, name, create=False, private=True)
                    if child is None:
                        raise PayloadRefusal("directory_changed")
                    try:
                        self._pin(name, child)
                    finally:
                        _close_fd(child)
            finally:
                _close_fd(namespace)
        finally:
            _close_fd(generic)

    @staticmethod
    def _captured(target: Path, existed: bool, data: bytes, mode: int,
                  now: float | None) -> Snapshot:
        if (not isinstance(target, Path) or not target.is_absolute()
                or str(target) != os.path.normpath(str(target))
                or len(str(target)) > 4096
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in str(target))
                or type(existed) is not bool or type(data) is not bytes
                or len(data) > MAX_CAPTURE_BYTES
                or type(mode) is not int or not 0 <= mode <= 0o7777
                or (not existed and (data or mode))):
            raise PayloadRefusal("invalid_capture")
        timestamp = time.time() if now is None else now
        try:
            valid_time = (type(timestamp) in {int, float}
                          and math.isfinite(timestamp) and timestamp >= 0)
        except OverflowError:
            valid_time = False
        if not valid_time:
            raise PayloadRefusal("invalid_timestamp")
        return Snapshot(path=str(target), existed=existed, blob_sha=_sha(data),
                        size=len(data), mode=mode, created_at=float(timestamp))

    def take_captured(self, target: Path, *, existed: bool, data: bytes,
                      mode: int, now: float | None = None) -> Snapshot:
        snap = self._captured(target, existed, data, mode, now)
        record = snap.canonical().encode("utf-8")
        if len(record) > MAX_METADATA_BYTES:
            raise PayloadRefusal("record_too_large")
        with self._write() as (_generic, _namespace, records, blobs):
            _install_blob(blobs, snap.blob_sha, data)
            _install(records, snap.ref + ".json", record, cap=MAX_METADATA_BYTES)
        return snap

    def put_blob(self, data: bytes) -> str:
        if type(data) is not bytes or len(data) > MAX_CAPTURE_BYTES:
            raise PayloadRefusal("invalid_blob")
        sha = _sha(data)
        with self._write() as (_generic, _namespace, _records, blobs):
            _install_blob(blobs, sha, data)
        return sha

    @staticmethod
    def _record(raw: bytes, ref: str) -> Snapshot:
        try:
            obj = json.loads(raw)
            if type(obj) is not dict or set(obj) != _RECORD_KEYS:
                raise ValueError
            if (type(obj["path"]) is not str or not obj["path"]
                    or not Path(obj["path"]).is_absolute()
                    or len(obj["path"]) > 4096
                    or obj["path"] != os.path.normpath(obj["path"])
                    or any(ord(char) < 32 or 127 <= ord(char) <= 159
                           for char in obj["path"])
                    or type(obj["existed"]) is not bool
                    or not _ref(obj["blob_sha"])
                    or type(obj["size"]) is not int
                    or not 0 <= obj["size"] <= MAX_CAPTURE_BYTES
                    or type(obj["mode"]) is not int or not 0 <= obj["mode"] <= 0o7777
                    or (not obj["existed"] and (obj["size"] or obj["mode"]
                                                    or obj["blob_sha"] != _sha(b"")))
                    or type(obj["created_at"]) not in {int, float}
                    or not math.isfinite(obj["created_at"]) or obj["created_at"] < 0):
                raise ValueError
            snap = Snapshot(**obj)
            if snap.canonical().encode("utf-8") != raw or snap.ref != ref:
                raise ValueError
            return snap
        except (UnicodeError, ValueError, TypeError, KeyError, OverflowError) as exc:
            raise PayloadRefusal("record_invalid") from exc

    def load(self, ref: str) -> Snapshot | None:
        if not _ref(ref):
            raise PayloadRefusal("invalid_ref")
        with self._read() as handles:
            if handles is None:
                return None
            _generic, _namespace, records, _blobs = handles
            found = _read_file(records, ref + ".json", cap=MAX_METADATA_BYTES)
            return None if found is None else self._record(found[0], ref)

    def blob(self, sha: str, size: int) -> bytes | None:
        if not _ref(sha) or type(size) is not int or not 0 <= size <= MAX_CAPTURE_BYTES:
            raise PayloadRefusal("invalid_blob_ref")
        if sha == EMPTY_BLOB_SHA and size == 0:
            return b""
        with self._read() as handles:
            if handles is None:
                return None
            _generic, _namespace, _records, blobs = handles
            found = _read_blob(blobs, sha)
            if found is None:
                return None
            if len(found[0]) != size or _sha(found[0]) != sha:
                raise PayloadRefusal("blob_invalid")
            return found[0]

    def inventory(self) -> dict:
        with self._read() as handles:
            if handles is None:
                return {"complete": True, "state": "absent", "physical_bytes": 0,
                        "record_bytes": 0, "blob_bytes": 0, "marker_bytes": 0,
                        "records": {}, "blobs": {}, "identity": {}}
            generic, namespace, records_dir, blobs_dir = handles
            marker = _read_file(namespace, "format.json", cap=MAX_METADATA_BYTES)
            if marker is None:
                raise PayloadRefusal("marker_missing")
            record_names = sorted(_listdir_fd(records_dir))
            blob_names = sorted(_listdir_fd(blobs_dir))
            if len(record_names) + len(blob_names) > MAX_INVENTORY_ASSETS:
                return {"complete": False, "state": "limit_exceeded",
                        "physical_bytes": None, "records": {}, "blobs": {},
                        "identity": {}}
            record_rows = {}
            blob_rows = {}
            record_bytes = blob_bytes = hashed_bytes = unverified = 0
            for name in record_names:
                ref = name[:-5] if name.endswith(".json") else None
                if not _ref(ref):
                    raise PayloadRefusal("record_name_invalid")
                info = _stat_in_dir(records_dir, name)
                if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_METADATA_BYTES):
                    raise PayloadRefusal("record_invalid")
                if record_bytes + info.st_size > MAX_INVENTORY_READ_BYTES:
                    return {"complete": False, "state": "limit_exceeded",
                            "physical_bytes": None, "records": {}, "blobs": {},
                            "identity": {}}
                found = _read_file(records_dir, name, cap=MAX_METADATA_BYTES)
                if found is None:
                    raise PayloadRefusal("inventory_changed")
                snap = self._record(found[0], ref)
                record_bytes += found[1].st_size
                record_rows[ref] = {"blob_sha": snap.blob_sha, "size": snap.size,
                                    "created_at": snap.created_at, "path": snap.path,
                                    "physical_size": found[1].st_size,
                                    "fingerprint": _fingerprint(found[1])}
            for name in blob_names:
                if not _ref(name):
                    raise PayloadRefusal("blob_name_invalid")
                info = _stat_in_dir(blobs_dir, name)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CAPTURE_BYTES:
                    raise PayloadRefusal("blob_invalid")
                if record_bytes + hashed_bytes + info.st_size > MAX_INVENTORY_READ_BYTES:
                    # Past the read budget a blob is accounted by its identity alone; blob()
                    # still checks its hash on every read. Refusing here locked restore,
                    # diff and the prune/clear that would shrink the store, for good
                    # (review of #1321).
                    blob_bytes += info.st_size
                    unverified += 1
                    blob_rows[name] = {"physical_size": info.st_size,
                                       "fingerprint": _fingerprint(info)}
                    continue
                found = _read_blob(blobs_dir, name)
                if found is None or _sha(found[0]) != name:
                    raise PayloadRefusal("blob_invalid")
                hashed_bytes += found[1].st_size
                blob_bytes += found[1].st_size
                blob_rows[name] = {"physical_size": found[1].st_size,
                                   "fingerprint": _fingerprint(found[1])}
            if (sorted(_listdir_fd(records_dir)) != record_names
                    or sorted(_listdir_fd(blobs_dir)) != blob_names):
                raise PayloadRefusal("inventory_changed")
            for ref, row in record_rows.items():
                info = _stat_in_dir(records_dir, ref + ".json")
                if _fingerprint(info) != row["fingerprint"]:
                    raise PayloadRefusal("inventory_changed")
            for sha, row in blob_rows.items():
                info = _stat_in_dir(blobs_dir, sha)
                if _fingerprint(info) != row["fingerprint"]:
                    raise PayloadRefusal("inventory_changed")
            return {"complete": all(row["blob_sha"] in blob_rows for row in record_rows.values()),
                    "state": "ready", "physical_bytes": marker[1].st_size
                    + record_bytes + blob_bytes,
                    "record_bytes": record_bytes, "blob_bytes": blob_bytes,
                    "unverified_blobs": unverified,
                    "marker_bytes": marker[1].st_size, "records": record_rows,
                    "blobs": blob_rows,
                    "identity": {"generic": _fingerprint(_fstat_fd(generic)),
                                 "namespace": _fingerprint(_fstat_fd(namespace)),
                                 "records": _fingerprint(_fstat_fd(records_dir)),
                                 "blobs": _fingerprint(_fstat_fd(blobs_dir)),
                                 "marker": _fingerprint(marker[1])}}

    def collect_unreferenced(self, expected: dict, *, records: list[str],
                             blobs: list[str], current_check: Callable[[], bool]) -> dict:
        """Effect primitive: remove only previewed, verified owned assets under the caller's history lock.

        The caller must already have committed exact index-row removal. An
        exception after that point is uncertain and must never be replayed.
        """
        if (type(expected) is not dict or expected.get("complete") is not True
                or type(records) is not list or type(blobs) is not list
                or len(records) + len(blobs) > MAX_INVENTORY_ASSETS
                or any(not _ref(item) for item in [*records, *blobs])
                or len(set(records)) != len(records) or len(set(blobs)) != len(blobs)
                or not callable(current_check)):
            raise PayloadRefusal("invalid_collection_plan")
        current = self.inventory()
        # The claimed history/operation journal can update the generic root's
        # directory timestamp without changing the opened root identity.
        generic_now = current.get("identity", {}).get("generic")
        generic_expected = expected.get("identity", {}).get("generic")
        if generic_expected is not None:
            if (generic_now is None or
                    (generic_now.get("dev"), generic_now.get("ino")) !=
                    (generic_expected.get("dev"), generic_expected.get("ino"))):
                raise PayloadRefusal("directory_changed")
            current["identity"]["generic"] = generic_expected
        if current != expected:
            raise PayloadRefusal("inventory_changed")
        if (any(ref not in expected["records"] for ref in records)
                or any(sha not in expected["blobs"] for sha in blobs)):
            raise PayloadRefusal("asset_not_previewed")
        removed = {"records": [], "blobs": [], "bytes": 0}
        if not records and not blobs:
            return removed
        with self._read() as handles:
            if handles is None:
                raise PayloadRefusal("inventory_changed")
            _generic, namespace, record_dir, blob_dir = handles
            pending_records = set(expected["records"])
            pending_blobs = set(expected["blobs"])
            for kind, names, parent, pending, rows in (
                ("records", records, record_dir, pending_records, expected["records"]),
                ("blobs", blobs, blob_dir, pending_blobs, expected["blobs"]),
            ):
                for ref in names:
                    if not current_check():
                        raise PayloadRefusal("authority_changed")
                    self._check_paths()
                    present = set(_listdir_fd(parent))
                    expected_names = {item + (".json" if kind == "records" else "")
                                      for item in pending}
                    if present != expected_names:
                        raise PayloadRefusal("inventory_changed")
                    name = ref + (".json" if kind == "records" else "")
                    found = _read_file(parent, name, cap=MAX_METADATA_BYTES if kind == "records"
                                       else MAX_CAPTURE_BYTES)
                    if found is None or _fingerprint(found[1]) != rows[ref]["fingerprint"]:
                        raise PayloadRefusal("asset_changed")
                    if kind == "records":
                        self._record(found[0], ref)
                    elif _sha(open_file(found[0])) != ref:
                        raise PayloadRefusal("blob_invalid")
                    if not current_check():
                        raise PayloadRefusal("authority_changed")
                    self._claim_verified_asset(namespace, parent, name, found[0],
                                               rows[ref]["fingerprint"], current_check)
                    pending.remove(ref)
                    removed[kind].append(ref)
                    removed["bytes"] += rows[ref]["physical_size"]
        return removed

    def _claim_verified_asset(self, namespace: int, parent: int, name: str,
                              expected_data: bytes, expected_fingerprint: dict,
                              current_check: Callable[[], bool]) -> None:
        """Move a replaceable source name into a private, unlistable capability dir.

        The original name may be swapped until rename, so the moved inode and
        bytes are checked after the atomic move. The random capability name is
        never exposed in the shared, listable records/blobs directories. On a
        mismatch or interruption, retain the claimed content and refuse future
        inventory until an owner inspects the quarantine.
        """
        claim_dir_name = ".nerva-gc-" + secrets.token_hex(16)
        claim_name = secrets.token_hex(32)
        if sys.platform == "win32":
            claim_dir = _open_child(namespace, claim_dir_name, create=True, private=True)
            if claim_dir is None:
                raise PayloadRefusal("directory_invalid")
            moved = False
            removed = False
            try:
                if not current_check():
                    raise PayloadRefusal("authority_changed")
                _rename_at(name, claim_name, src_dir_fd=parent, dst_dir_fd=claim_dir)
                moved = True
                cap = MAX_METADATA_BYTES if name.endswith(".json") else MAX_CAPTURE_BYTES
                claimed = _read_file(claim_dir, claim_name, cap=cap)
                if claimed is None or claimed[0] != expected_data:
                    raise PayloadRefusal("claimed_asset_changed")
                for key in ("dev", "ino", "size", "mode", "nlink", "uid", "mtime_ns"):
                    if _fingerprint(claimed[1])[key] != expected_fingerprint[key]:
                        raise PayloadRefusal("claimed_asset_changed")
                if not current_check():
                    raise PayloadRefusal("authority_changed")
                before = _stat_in_dir(claim_dir, claim_name)
                if _fingerprint(before) != _fingerprint(claimed[1]):
                    raise PayloadRefusal("claimed_asset_changed")
                _unlink_at(claim_name, dir_fd=claim_dir)
                removed = True
                _close_fd(claim_dir)
                claim_dir = None
                _rmdir_at(claim_dir_name, dir_fd=namespace)
            finally:
                _close_fd(claim_dir)
                if not moved and not removed:
                    with contextlib.suppress(OSError):
                        _rmdir_at(claim_dir_name, dir_fd=namespace)
            return
        os.mkdir(claim_dir_name, mode=0o700, dir_fd=namespace)
        claim_dir = None
        moved = False
        removed = False
        try:
            claim_dir = os.open(claim_dir_name, _OPEN_DIR, dir_fd=namespace)
            _dir_info(claim_dir, private=True)
            os.fchmod(claim_dir, 0o300)  # write + traverse; capability name cannot be listed
            os.fsync(namespace)
            if not current_check():
                raise PayloadRefusal("authority_changed")
            _rename_at(name, claim_name, src_dir_fd=parent, dst_dir_fd=claim_dir)
            moved = True
            os.fsync(parent)
            os.fsync(claim_dir)
            cap = MAX_METADATA_BYTES if name.endswith(".json") else MAX_CAPTURE_BYTES
            claimed = _read_file(claim_dir, claim_name, cap=cap)
            if claimed is None or claimed[0] != expected_data:
                raise PayloadRefusal("claimed_asset_changed")
            # Rename updates ctime, so compare the immutable inode, owner,
            # mode, size and mtime plus the verified complete byte stream.
            for key in ("dev", "ino", "size", "mode", "nlink", "uid", "mtime_ns"):
                if _fingerprint(claimed[1])[key] != expected_fingerprint[key]:
                    raise PayloadRefusal("claimed_asset_changed")
            if not current_check():
                raise PayloadRefusal("authority_changed")
            fd = os.open(claim_name, _OPEN_FILE, dir_fd=claim_dir)
            try:
                before = os.fstat(fd)
                if _fingerprint(before) != _fingerprint(claimed[1]):
                    raise PayloadRefusal("claimed_asset_changed")
                _unlink_at(claim_name, dir_fd=claim_dir)
                removed = True
                after = os.fstat(fd)
                if _identity(after) != _identity(before) or after.st_nlink != 0:
                    raise PayloadRefusal("claimed_asset_changed")
                os.fsync(claim_dir)
            finally:
                os.close(fd)
            os.rmdir(claim_dir_name, dir_fd=namespace)
            os.fsync(namespace)
        finally:
            if claim_dir is not None:
                os.close(claim_dir)
            if not moved and not removed:
                with contextlib.suppress(OSError):
                    os.rmdir(claim_dir_name, dir_fd=namespace)
                with contextlib.suppress(OSError):
                    os.fsync(namespace)
