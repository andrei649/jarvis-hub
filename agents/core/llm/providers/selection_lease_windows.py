"""Windows side of the settings-selection lease; no selection authority here.

The POSIX lease is a flock on a 0600 lock file inside a directory nobody else can
write. This is the same contract with Windows parts:

* the lock file is created by us with a protected owner-only access list, the way
  ``persistence.private_file`` creates its files, and is verified on every acquisition;
* the store's directory and the store itself must name nobody but this user, SYSTEM
  and Administrators in their access lists, inherited or not;
* the lease is ``LockFileEx`` on one byte of the lock file, shared or exclusive,
  never waiting, held by the open handle until it is closed.

Objects are opened without following a final reparse point, and names are re-checked
against the held handles after the lock is taken.
"""
from __future__ import annotations

import ctypes
import os
from functools import lru_cache
from pathlib import Path

_TRUSTED = frozenset({"S-1-5-18", "S-1-5-32-544"})          # SYSTEM, Administrators
_PLACEHOLDERS = frozenset({"S-1-3-0", "S-1-3-4"})           # CREATOR OWNER, OWNER RIGHTS
_INVALID = ctypes.c_void_p(-1).value
_LOCK_VIOLATION, _IO_PENDING = 33, 997
_NOT_FOUND = frozenset({2, 3})


class LeaseBusy(Exception):
    """Another reader or writer holds the lease."""


class LeaseNotPrivate(Exception):
    """The store or its directory can be changed by another account."""


class LeaseUnavailable(Exception):
    """The lease cannot be proven; the message says which part."""


@lru_cache(maxsize=1)
def _native():
    from ctypes import wintypes as w

    from agents.core.persistence.private_file import _windows_native

    api, _shared_advapi, _shared_kernel, _attributes = _windows_native()
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                    ("Offset", w.DWORD), ("OffsetHigh", w.DWORD), ("hEvent", w.HANDLE)]

    class AceHeader(ctypes.Structure):
        _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", w.WORD)]

    class AclSize(ctypes.Structure):
        _fields_ = [("AceCount", w.DWORD), ("AclBytesInUse", w.DWORD), ("AclBytesFree", w.DWORD)]

    kernel.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.CloseHandle.restype = w.BOOL
    kernel.LockFileEx.argtypes = (w.HANDLE, w.DWORD, w.DWORD, w.DWORD, w.DWORD, ctypes.c_void_p)
    kernel.LockFileEx.restype = w.BOOL
    kernel.UnlockFileEx.argtypes = (w.HANDLE, w.DWORD, w.DWORD, w.DWORD, ctypes.c_void_p)
    kernel.UnlockFileEx.restype = w.BOOL
    advapi.GetSecurityInfo.argtypes = (
        w.HANDLE, ctypes.c_int, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    advapi.GetSecurityInfo.restype = w.DWORD
    advapi.GetAclInformation.argtypes = (ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.c_int)
    advapi.GetAclInformation.restype = w.BOOL
    advapi.GetAce.argtypes = (ctypes.c_void_p, w.DWORD, ctypes.POINTER(ctypes.c_void_p))
    advapi.GetAce.restype = w.BOOL
    advapi.IsValidSid.argtypes = (ctypes.c_void_p,)
    advapi.IsValidSid.restype = w.BOOL
    return api, advapi, kernel, Overlapped, AceHeader, AclSize


def _open(path: Path, access: int, *, directory: bool = False, share: int = 0x7) -> int | None:
    """Open an existing object without following its final reparse point; None when absent."""
    _api, _advapi, kernel, *_ = _native()
    flags = 0x00200000 | (0x02000000 if directory else 0)   # OPEN_REPARSE_POINT, BACKUP_SEMANTICS
    handle = kernel.CreateFileW(str(path), access, share, None, 3, flags, None)
    if handle == _INVALID:
        code = ctypes.get_last_error()
        if code in _NOT_FOUND:
            return None
        raise LeaseUnavailable(f"selection lock path unavailable ({code})")
    return handle


def _stamp(handle: int, *, directory: bool):
    from agents.core.checkpoint_windows_fs import WindowsFsRefusal

    api = _native()[0]
    try:
        stamp = api.stamp(handle)
    except WindowsFsRefusal as exc:
        raise LeaseUnavailable("selection store identity is unavailable") from exc
    if (stamp.is_directory is not directory or stamp.delete_pending or stamp.reparse_tag
            or stamp.attributes & 0x400 or (not directory and stamp.links != 1)):
        raise LeaseUnavailable("selection store has an unsafe or aliased identity")
    return stamp


def _names_only_us(handle: int) -> bool:
    """True when the owner and every allowing entry are this user, SYSTEM or Administrators."""
    api, advapi, kernel, _overlapped, AceHeader, AclSize = _native()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    if advapi.GetSecurityInfo(handle, 1, 0x1 | 0x4, ctypes.byref(owner), None,
                              ctypes.byref(dacl), None, ctypes.byref(descriptor)):
        raise LeaseUnavailable("selection store access list is unavailable")
    try:
        if not owner.value or not dacl.value:           # no owner, or a null list: open to all
            return False
        ours = _TRUSTED | {api._current_sid()}
        if api._sid(owner.value) not in ours:
            return False
        size = AclSize()
        if not advapi.GetAclInformation(dacl, ctypes.byref(size), ctypes.sizeof(size), 2):
            raise LeaseUnavailable("selection store access list is unavailable")
        for index in range(size.AceCount):
            ace = ctypes.c_void_p()
            if not advapi.GetAce(dacl, index, ctypes.byref(ace)):
                raise LeaseUnavailable("selection store access list is unavailable")
            header = ctypes.cast(ace, ctypes.POINTER(AceHeader)).contents
            if header.AceType == 1:                     # a denial takes nothing from us
                continue
            if header.AceType != 0 or header.AceSize < 16 or not advapi.IsValidSid(ace.value + 8):
                return False                            # an entry kind we cannot read
            if api._sid(ace.value + 8) not in ours | _PLACEHOLDERS:
                return False
        return True
    finally:
        kernel.LocalFree(descriptor)


def _lock_handle(lock: Path) -> int:
    """The lock file, created private when absent, verified private either way."""
    from agents.core.checkpoint_windows_fs import WindowsFsRefusal
    from agents.core.persistence.private_file import _create_windows_private, _verify_windows_acl

    api = _native()[0]
    for _ in range(3):
        try:
            _close(_create_windows_private(lock))
        except FileExistsError:
            pass
        except (OSError, WindowsFsRefusal) as exc:
            raise LeaseUnavailable("selection lock path unavailable") from exc
        # Read, write and READ_CONTROL; others may open it too, but not delete it under us.
        handle = _open(lock, 0x80000000 | 0x40000000 | 0x20000, share=0x3)
        if handle is None:                                          # removed in between
            continue
        try:
            _stamp(handle, directory=False)
            _verify_windows_acl(api.acl_info(handle))
            return handle
        except WindowsFsRefusal as exc:
            _close(handle)
            raise LeaseUnavailable("selection lock identity is unsafe") from exc
        except BaseException:
            _close(handle)
            raise
    raise LeaseUnavailable("selection lock path unavailable")


def _close(handle: int) -> None:
    _native()[2].CloseHandle(handle)


def _same_object(path: Path, held, *, directory: bool) -> bool:
    handle = _open(path, 0x80 | 0x20000, directory=directory)
    if handle is None:
        return False
    try:
        return _native()[0].stamp(handle).identity == held.identity
    finally:
        _close(handle)


def _validate_store(path: Path, *, allow_missing: bool) -> None:
    handle = _open(path, 0x80 | 0x20000)
    if handle is None:
        if allow_missing:       # first built-in initialization owns the gate before the store exists
            return
        raise LeaseUnavailable("selection store does not exist")
    try:
        _stamp(handle, directory=False)
        if not _names_only_us(handle):
            raise LeaseNotPrivate("selection store is not privately owned")
    finally:
        _close(handle)


def refuse_aliased_store(path: Path) -> None:
    """Even unfenced, a built-in writer never writes through a second name of a store."""
    handle = _open(path, 0x80 | 0x20000)
    if handle is not None:
        try:
            _stamp(handle, directory=False)
        finally:
            _close(handle)


def acquire(path: Path, *, exclusive: bool, allow_missing: bool) -> int:
    """Return a handle that holds the lease; ``release`` gives it back."""
    _api, _advapi, kernel, Overlapped, *_ = _native()
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LeaseUnavailable("selection lock path unavailable") from exc
    root = _open(parent, 0x80 | 0x20000, directory=True)
    if root is None:
        raise LeaseUnavailable("selection store directory is not a directory")
    try:
        root_stamp = _stamp(root, directory=True)
        if not _names_only_us(root):
            refuse_aliased_store(path)
            raise LeaseNotPrivate("selection store directory is not privately owned")
        lock = parent / f".{path.name}.selection.lock"
        handle = _lock_handle(lock)
        try:
            held = _stamp(handle, directory=False)
            flags = 0x1 | (0x2 if exclusive else 0)     # FAIL_IMMEDIATELY, EXCLUSIVE_LOCK
            if not kernel.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(Overlapped())):
                code = ctypes.get_last_error()
                if code in (_LOCK_VIOLATION, _IO_PENDING):
                    raise LeaseBusy("selection lease busy; no settings written")
                raise LeaseUnavailable("selection lease unavailable")
            if not _same_object(lock, held, directory=False):
                raise LeaseUnavailable("selection lock changed during acquisition")
            if not _same_object(parent, root_stamp, directory=True):
                raise LeaseUnavailable("selection store directory changed during acquisition")
            _validate_store(path, allow_missing=allow_missing)
            return handle
        except BaseException:
            _close(handle)                              # closing the handle drops any lock on it
            raise
    finally:
        _close(root)


def release(handle: int) -> None:
    _api, _advapi, kernel, Overlapped, *_ = _native()
    try:
        kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(Overlapped()))
    finally:
        kernel.CloseHandle(handle)


SUPPORTED = os.name == "nt"
