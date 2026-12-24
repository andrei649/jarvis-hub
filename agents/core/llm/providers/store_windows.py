"""Windows filesystem, ACL, and LockFileEx primitives for the signed provider store.

Mirrors the POSIX guarantees of ``packages.py``, ``selection_consent.py``,
``credentials.py``, ``lifecycle_gates.py``, ``candidates.py``, and ``hook_runtime.py``
using native Windows handles without following reparse points, protected owner-only
DACLs (current user + SYSTEM + Administrators), and ``LockFileEx`` byte-range leases.
"""

from __future__ import annotations

import ctypes
import os
import secrets
from contextlib import contextmanager, suppress
from functools import lru_cache
from pathlib import Path

from agents.core.checkpoint_windows_fs import WindowsFsRefusal
from agents.core.persistence.private_file import (
    _create_windows_private,
    _verify_windows_acl,
    atomic_private_write,
)

from .selection_lease_windows import (
    LeaseNotPrivate,
    LeaseUnavailable,
    _close,
    _lock_handle,
    _names_only_us,
    _native,
    _open,
    _same_object,
    _stamp,
    release,
)

_INVALID = ctypes.c_void_p(-1).value
_LOCK_VIOLATION, _IO_PENDING = 33, 997
_ALREADY_EXISTS = frozenset({80, 183})  # ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS
_DACL_PROTECTED_INFO = 0x00000004 | 0x80000000  # DACL_SECURITY_INFORMATION | PROTECTED_DACL


@lru_cache(maxsize=1)
def _win_ext():
    from ctypes import wintypes as w

    from agents.core.persistence.private_file import _windows_native

    api, advapi, kernel, SecurityAttributes = _windows_native()
    _, _, _, Overlapped, *_ = _native()

    kernel.CreateDirectoryW.argtypes = (w.LPCWSTR, ctypes.c_void_p)
    kernel.CreateDirectoryW.restype = w.BOOL
    kernel.ReadFile.argtypes = (
        w.HANDLE,
        ctypes.c_void_p,
        w.DWORD,
        ctypes.POINTER(w.DWORD),
        ctypes.c_void_p,
    )
    kernel.ReadFile.restype = w.BOOL
    kernel.WriteFile.argtypes = (
        w.HANDLE,
        ctypes.c_void_p,
        w.DWORD,
        ctypes.POINTER(w.DWORD),
        ctypes.c_void_p,
    )
    kernel.WriteFile.restype = w.BOOL
    kernel.FlushFileBuffers.argtypes = (w.HANDLE,)
    kernel.FlushFileBuffers.restype = w.BOOL
    advapi.GetSecurityDescriptorDacl.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(w.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(w.BOOL),
    )
    advapi.GetSecurityDescriptorDacl.restype = w.BOOL
    advapi.SetSecurityInfo.argtypes = (
        w.HANDLE,
        ctypes.c_int,
        w.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    advapi.SetSecurityInfo.restype = w.DWORD
    return api, advapi, kernel, SecurityAttributes, Overlapped


def _identity_tuple(stamp) -> tuple[int, int]:
    return (
        int.from_bytes(stamp.identity.volume_serial, "little"),
        int.from_bytes(stamp.identity.file_id, "little"),
    )


def _dir_sddl(sid: str) -> str:
    return f"O:{sid}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{sid})"


def _create_private_dir(path: Path) -> None:
    api, advapi, kernel, SecurityAttributes, _ = _win_ext()
    descriptor = ctypes.c_void_p()
    sddl = _dir_sddl(api._current_sid())
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attrs)):
            code = ctypes.get_last_error()
            if code in _ALREADY_EXISTS:
                raise FileExistsError(str(path))
            raise ctypes.WinError(code)
    finally:
        kernel.LocalFree(descriptor)


def _harden_dir_handle(handle: int) -> None:
    from ctypes import wintypes as w

    api, advapi, kernel, _, _ = _win_ext()
    descriptor = ctypes.c_void_p()
    sddl = _dir_sddl(api._current_sid())
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present = w.BOOL()
        defaulted = w.BOOL()
        dacl = ctypes.c_void_p()
        if not advapi.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ) or not present.value:
            raise ctypes.WinError(ctypes.get_last_error() or 1336)
        err = advapi.SetSecurityInfo(handle, 1, _DACL_PROTECTED_INFO, None, None, dacl, None)
        if err != 0:
            raise ctypes.WinError(err)
    finally:
        kernel.LocalFree(descriptor)


def open_verified_dir_chain(path: Path) -> tuple[int, object]:
    """Walk an existing directory from its drive root without following reparse points."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("directory must be an absolute path without traversal")
    current = Path(path.anchor)
    try:
        handle = _open(current, 0x80 | 0x20000, directory=True)
    except LeaseUnavailable as exc:
        raise OSError(str(exc)) from exc
    if handle is None:
        raise FileNotFoundError(str(current))
    try:
        stamp = _stamp(handle, directory=True)
        for part in path.parts[1:]:
            if not part or part in {".", ".."} or "/" in part or "\\" in part:
                raise ValueError("invalid path component")
            target = current / part
            try:
                child = _open(target, 0x80 | 0x20000, directory=True)
            except LeaseUnavailable as exc:
                raise OSError(str(exc)) from exc
            if child is None:
                raise FileNotFoundError(str(target))
            try:
                stamp = _stamp(child, directory=True)
            except BaseException as exc:
                _close(child)
                raise OSError("directory component is a reparse point or non-directory") from exc
            _close(handle)
            handle = child
            current = target
        result = handle
        handle = None
        return result, stamp
    except LeaseUnavailable as exc:
        raise OSError(str(exc)) from exc
    finally:
        if handle is not None:
            _close(handle)


def secure_root(
    path: Path,
    *,
    error_cls: type[Exception],
    create_intermediate: bool = True,
) -> tuple[Path, tuple[int, int]]:
    """Open every ancestor without links; make only an owned final root private."""
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
        raise error_cls("provider store root must be an absolute child path")
    current = Path(path.anchor)
    parent_handle: int | None = None
    try:
        parent_handle = _open(current, 0x80 | 0x20000, directory=True)
        if parent_handle is None:
            raise error_cls("provider store root cannot be opened safely")
        _stamp(parent_handle, directory=True)
        identity: tuple[int, int] | None = None
        for index, part in enumerate(path.parts[1:]):
            final = index == len(path.parts) - 2
            target = current / part
            access = 0x80 | 0x20000 | (0x40000 if final else 0)
            child_handle = _open(target, access, directory=True)
            if child_handle is None:
                if not final and not create_intermediate:
                    raise error_cls("provider store root or ancestor is unsafe")
                if not _names_only_us(parent_handle):
                    raise error_cls("provider store root or ancestor is unsafe")
                with suppress(FileExistsError):
                    _create_private_dir(target)
                child_handle = _open(target, access, directory=True)
                if child_handle is None:
                    raise error_cls("provider store root cannot be opened safely")
            try:
                child_stamp = _stamp(child_handle, directory=True)
                if final:
                    if not _names_only_us(parent_handle) or not _names_only_us(child_handle):
                        raise error_cls("provider store root or ancestor is unsafe")
                    _harden_dir_handle(child_handle)
                    if not _names_only_us(child_handle):
                        raise error_cls("provider store root or ancestor is unsafe")
                    identity = _identity_tuple(child_stamp)
            except BaseException:
                _close(child_handle)
                raise
            _close(parent_handle)
            parent_handle = child_handle
            current = target
        if identity is None:
            raise error_cls("provider store root or ancestor is unsafe")
        return path, identity
    except error_cls:
        raise
    except (OSError, WindowsFsRefusal, LeaseUnavailable, LeaseNotPrivate) as exc:
        raise error_cls("provider store root or ancestor is unsafe") from exc
    finally:
        if parent_handle is not None:
            _close(parent_handle)


def _read_handle_bytes(handle: int, limit: int) -> bytes:
    from ctypes import wintypes as w

    _, _, kernel, _, _ = _win_ext()
    chunks: list[bytes] = []
    remaining = limit
    while remaining > 0:
        step = min(remaining, 64 * 1024)
        buf = ctypes.create_string_buffer(step)
        got = w.DWORD(0)
        if not kernel.ReadFile(handle, buf, step, ctypes.byref(got), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if got.value == 0:
            break
        chunks.append(buf.raw[: got.value])
        remaining -= got.value
    return b"".join(chunks)


def _write_handle_bytes(handle: int, data: bytes) -> None:
    from ctypes import wintypes as w

    _, _, kernel, _, _ = _win_ext()
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        chunk = bytes(view[offset : offset + 64 * 1024])
        wrote = w.DWORD(0)
        if not kernel.WriteFile(handle, chunk, len(chunk), ctypes.byref(wrote), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if wrote.value == 0:
            raise OSError("short write on Windows handle")
        offset += wrote.value
    if not kernel.FlushFileBuffers(handle):
        raise ctypes.WinError(ctypes.get_last_error())


def read_regular_bytes(
    path: Path,
    *,
    max_bytes: int,
    require_private: bool = False,
) -> tuple[bytes, object]:
    """Read up to ``max_bytes + 1`` from a verified non-reparse regular file."""
    try:
        handle = _open(path, 0x80000000 | 0x80 | 0x20000, directory=False, share=0x7)
    except LeaseUnavailable as exc:
        raise OSError(str(exc)) from exc
    if handle is None:
        raise FileNotFoundError(str(path))
    try:
        try:
            first = _stamp(handle, directory=False)
            if require_private and not _names_only_us(handle):
                raise PermissionError("file is not private to current user")
        except LeaseUnavailable as exc:
            raise OSError(str(exc)) from exc
        if first.size > max_bytes:
            return b"\x00" * (max_bytes + 1), first
        raw = _read_handle_bytes(handle, max_bytes + 1)
        try:
            after = _stamp(handle, directory=False)
        except LeaseUnavailable as exc:
            raise OSError(str(exc)) from exc
        if after != first or len(raw) != first.size:
            raise OSError("file changed during read")
        return raw, first
    finally:
        _close(handle)


def check_private_file(path: Path, *, maximum: int, error_cls: type[Exception], message: str) -> bool:
    """Return False when absent, True when private regular unaliased bounded file."""
    try:
        handle = _open(path, 0x80 | 0x20000, directory=False, share=0x7)
    except LeaseUnavailable as exc:
        raise error_cls(message) from exc
    if handle is None:
        return False
    try:
        stamp = _stamp(handle, directory=False)
        if stamp.size > maximum or not _names_only_us(handle):
            raise error_cls(message)
        return True
    except error_cls:
        raise
    except (OSError, WindowsFsRefusal, LeaseUnavailable, LeaseNotPrivate) as exc:
        raise error_cls(message) from exc
    finally:
        _close(handle)


def sync_private_file(path: Path, *, maximum: int, error_cls: type[Exception], message: str) -> None:
    """Verify private regular file identity and flush its buffers."""
    _, _, kernel, _, _ = _win_ext()
    try:
        # FILE_APPEND_DATA (0x4) or GENERIC_WRITE allows FlushFileBuffers on owned files.
        handle = _open(path, 0x80000000 | 0x40000000 | 0x80 | 0x20000, directory=False, share=0x7)
    except LeaseUnavailable as exc:
        raise error_cls(message) from exc
    if handle is None:
        return
    try:
        stamp = _stamp(handle, directory=False)
        if stamp.size > maximum or not _names_only_us(handle):
            raise error_cls(message)
        if not kernel.FlushFileBuffers(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _same_object(path, stamp, directory=False):
            raise error_cls(message)
    except error_cls:
        raise
    except (OSError, WindowsFsRefusal, LeaseUnavailable, LeaseNotPrivate) as exc:
        raise error_cls(message) from exc
    finally:
        _close(handle)


def atomic_write_bytes(target: Path, content: bytes) -> None:
    """Atomically write bytes via a verified private staging file."""

    def _writer(stage: Path) -> None:
        with open(stage, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

    atomic_private_write(target, _writer)


def acquire_lock(lock_path: Path, *, exclusive: bool, blocking: bool) -> int:
    """Acquire a verified private LockFileEx lease; raises BlockingIOError when busy."""
    _, _, kernel, _, Overlapped = _win_ext()
    try:
        handle = _lock_handle(lock_path)
    except (LeaseUnavailable, LeaseNotPrivate, WindowsFsRefusal, OSError) as exc:
        raise OSError(str(exc)) from exc
    try:
        held = _stamp(handle, directory=False)
        flags = (0 if blocking else 0x1) | (0x2 if exclusive else 0)
        if not kernel.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(Overlapped())):
            code = ctypes.get_last_error()
            if not blocking and code in (_LOCK_VIOLATION, _IO_PENDING):
                raise BlockingIOError(code, "lock busy")
            raise ctypes.WinError(code)
        if not _same_object(lock_path, held, directory=False):
            raise OSError("lock identity changed during acquisition")
        return handle
    except BaseException:
        _close(handle)
        raise


def release_lock(handle: int) -> None:
    release(handle)


@contextmanager
def exclusive_lock(lock_path: Path, *, error_cls: type[Exception], message: str):
    try:
        handle = acquire_lock(lock_path, exclusive=True, blocking=True)
    except OSError as exc:
        raise error_cls(message) from exc
    try:
        yield handle
    finally:
        release_lock(handle)


def selection_consent_key(
    root: Path,
    key_name: str,
    *,
    create: bool,
    error_cls: type[Exception],
) -> bytes:
    """Read or exclusively publish the 32-byte selection consent HMAC key on Windows."""
    path, identity = secure_root(root, error_cls=error_cls)

    def _verify_root() -> None:
        if secure_root(path, error_cls=error_cls)[1] != identity:
            raise error_cls("selection consent root changed")

    def _read(*, absent_ok: bool = False) -> bytes | None:
        key_path = path / key_name
        try:
            handle = _open(key_path, 0x80000000 | 0x80 | 0x20000, directory=False, share=0x7)
        except LeaseUnavailable as exc:
            raise error_cls("selection consent key unavailable") from exc
        if handle is None:
            if absent_ok:
                return None
            raise error_cls("selection consent key unavailable")
        try:
            opened = _stamp(handle, directory=False)
            if opened.size != 32 or not _names_only_us(handle):
                raise error_cls("selection consent key unsafe")
            if not _same_object(key_path, opened, directory=False):
                raise error_cls("selection consent key unsafe")
            raw = _read_handle_bytes(handle, 33)
            after = _stamp(handle, directory=False)
            if len(raw) != 32 or after.size != 32 or after.identity != opened.identity:
                raise error_cls("selection consent key changed")
            return raw
        except error_cls:
            raise
        except (OSError, WindowsFsRefusal, LeaseUnavailable, LeaseNotPrivate) as exc:
            raise error_cls("selection consent key unavailable") from exc
        finally:
            _close(handle)

    _verify_root()
    existing = _read(absent_ok=create)
    if existing is not None:
        return existing
    temp_path = path / f".selection-consent-{secrets.token_hex(16)}"
    handle: int | None = None
    try:
        handle = _create_windows_private(temp_path)
        _verify_windows_acl(_win_ext()[0].acl_info(handle))
        _write_handle_bytes(handle, secrets.token_bytes(32))
        _close(handle)
        handle = None
        _verify_root()
        try:
            os.rename(temp_path, path / key_name)
            temp_path = None  # type: ignore[assignment]
        except FileExistsError:
            _read()
        _verify_root()
        result = _read()
        if result is None:
            raise error_cls("selection consent key unavailable")
        return result
    except error_cls:
        raise
    except (OSError, WindowsFsRefusal) as exc:
        raise error_cls("selection consent key unavailable") from exc
    finally:
        if handle is not None:
            _close(handle)
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)


def snapshot_directory(
    directory: Path,
    *,
    max_depth: int,
    max_files: int,
    max_file_bytes: int,
    max_package_bytes: int,
    error_cls: type[Exception],
) -> tuple[tuple[tuple[str, bytes], ...], tuple[str, ...]]:
    """Snapshot a candidate package directory without following reparse points."""
    api = _win_ext()[0]
    try:
        root_handle, root_stamp = open_verified_dir_chain(Path(directory))
    except (OSError, ValueError) as exc:
        raise error_cls("candidate directory is not a secure real directory") from exc

    files: list[tuple[str, bytes]] = []
    directories: list[str] = []
    total = 0
    entries = 0

    def walk(dir_handle: int, cur_path: Path, before_stamp, prefix: str, depth: int) -> None:
        nonlocal total, entries
        if depth > max_depth:
            raise error_cls("provider package exceeds directory depth")
        with os.scandir(cur_path) as scanner:
            names = sorted(entry.name for entry in scanner)
        entries += len(names)
        if entries > max_files * 2:
            raise error_cls("provider package exceeds entry count")
        for name in names:
            if (
                not name
                or name in {".", ".."}
                or "/" in name
                or "\\" in name
                or "\x00" in name
                or len(name.encode("utf-8")) > 255
            ):
                raise error_cls("invalid provider package member path")
            relative = f"{prefix}{name}"
            if len(relative.encode("utf-8")) > 1024:
                raise error_cls("provider package member path exceeds limit")
            child_path = cur_path / name
            probe = _open(child_path, 0x80 | 0x20000, directory=True, share=0x7)
            if probe is None:
                raise error_cls("provider package directory changed during snapshot")
            try:
                info = api.stamp(probe)
                if info.delete_pending or info.reparse_tag or (info.attributes & 0x400):
                    raise error_cls("provider package contains a link or special file")
                if info.is_directory:
                    directories.append(relative)
                    walk(probe, child_path, info, relative + "/", depth + 1)
                    continue
                if info.links != 1:
                    raise error_cls("provider package contains a link or special file")
                if info.size > max_file_bytes or total + info.size > max_package_bytes:
                    raise error_cls("provider package exceeds byte limit")
                if len(files) >= max_files:
                    raise error_cls("provider package exceeds file count")
                expected_id = info.identity
            finally:
                _close(probe)

            reader = _open(child_path, 0x80000000 | 0x80, directory=False, share=0x7)
            if reader is None:
                raise error_cls("provider package member changed during snapshot")
            try:
                first = _stamp(reader, directory=False)
                if first.identity != expected_id:
                    raise error_cls("provider package member changed type")
                limit = min(max_file_bytes, max_package_bytes - total) + 1
                raw = _read_handle_bytes(reader, limit)
                if len(raw) > max_file_bytes or total + len(raw) > max_package_bytes:
                    raise error_cls("provider package exceeds byte limit")
                after = _stamp(reader, directory=False)
                if after != first or len(raw) != first.size:
                    raise error_cls("provider package member changed during snapshot")
                files.append((relative, raw))
                total += len(raw)
            finally:
                _close(reader)

        with os.scandir(cur_path) as scanner:
            after_names = sorted(entry.name for entry in scanner)
        after_dir = _stamp(dir_handle, directory=True)
        if names != after_names or after_dir != before_stamp:
            raise error_cls("provider package directory changed during snapshot")

    try:
        walk(root_handle, Path(directory), root_stamp, "", 0)
    except error_cls:
        raise
    except (OSError, UnicodeError, WindowsFsRefusal, LeaseUnavailable) as exc:
        raise error_cls("provider package cannot be read safely") from exc
    finally:
        _close(root_handle)
    return tuple(sorted(files)), tuple(sorted(directories))


def list_candidate_subdirs(root: Path, *, max_entries: int, linked: list[str] | None = None) -> list[str]:
    """List immediate non-reparse child directories of a candidate root. A linked child ends
    the listing, or is named in *linked* when the caller gives that list."""
    api = _win_ext()[0]
    try:
        root_handle, _ = open_verified_dir_chain(root)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ValueError("candidate root contains a symlink or non-directory") from exc
    try:
        names: list[str] = []
        with os.scandir(root) as scanner:
            for entry in scanner:
                if len(names) >= max_entries:
                    raise ValueError("candidate root entry count exceeds limit")
                names.append(entry.name)
        directories: list[str] = []
        for name in sorted(names):
            try:
                probe = _open(root / name, 0x80 | 0x20000, directory=True, share=0x7)
            except LeaseUnavailable as exc:
                if linked is not None:
                    linked.append(name)
                    continue
                raise ValueError("candidate root contains a symlink") from exc
            if probe is None:
                continue
            try:
                info = api.stamp(probe)
                if info.reparse_tag or (info.attributes & 0x400):
                    if linked is not None:
                        linked.append(name)
                        continue
                    raise ValueError("candidate root contains a symlink")
                if info.is_directory and not info.delete_pending:
                    directories.append(name)
            finally:
                _close(probe)
        return directories
    finally:
        _close(root_handle)


def read_candidate_manifest(root: Path, directory: str, *, max_bytes: int,
                            name: str = "provider.json") -> bytes:
    """Read an immediate child's metadata file without following reparse points."""
    if not directory or directory in {".", ".."} or "/" in directory or "\\" in directory:
        raise ValueError("candidate directory escapes root")
    try:
        pkg_handle, _ = open_verified_dir_chain(Path(root) / directory)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError("candidate root contains a symlink or non-directory") from exc
    _close(pkg_handle)
    try:
        raw, stamp = read_regular_bytes(Path(root) / directory / name, max_bytes=max_bytes)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError("candidate manifest is a symlink or unreadable") from exc
    if stamp.size > max_bytes or len(raw) > max_bytes:
        raise ValueError("candidate manifest is not a bounded regular file")
    return raw


SUPPORTED = os.name == "nt"
