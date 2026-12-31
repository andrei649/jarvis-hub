"""Handle-relative Windows NTFS primitives for H011 file checkpoint history & payloads.

Keeps ``agents.core.checkpoint_windows_fs`` strictly read-only while providing the
handle-pinned directory walks, ``LockFileEx`` store locks, bounded reads, atomic
handle-relative replacements, and ``CheckpointPayloadStore`` asset operations on
Windows 11 NTFS. Imports no Windows DLL until called on ``win32``.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import secrets
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_EPOCH_100NS = 116_444_736_000_000_000
_REPARSE_ATTR = 0x400
_READONLY_ATTR = 0x1
_NORMAL_ATTR = 0x80


def stored_file_ids(dev: int, ino: int) -> tuple[int | str, int | str]:
    """Encode file identity so 128-bit NTFS FileIds fit SQLite's signed 64-bit INTEGER."""
    return (
        dev if dev < (1 << 63) else hex(dev),
        ino if ino < (1 << 63) else hex(ino),
    )


def stat_file_ids(info: os.stat_result | WinStat) -> tuple[int | str, int | str]:
    return stored_file_ids(info.st_dev, info.st_ino)


def is_reparse_or_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name == "nt":
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            return False
        if getattr(st, "st_reparse_tag", 0) or (getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
            return True
    return False


def sqlite_ro_uri(db_path: Path, *, immutable: bool = False) -> str:
    from urllib.parse import quote

    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    if os.name == "nt":
        return db_path.resolve(strict=False).as_uri() + suffix
    return "file:" + quote(str(db_path), safe="/") + suffix


@dataclass(frozen=True)
class WinStat:
    st_dev: int
    st_ino: int
    st_size: int
    st_mode: int
    st_nlink: int
    st_uid: int
    st_mtime_ns: int
    st_ctime_ns: int
    attributes: int = 0
    is_reparse: bool = False
    delete_pending: bool = False


def _ticks_to_ns(ticks: int) -> int:
    return (int(ticks) - _EPOCH_100NS) * 100


class _WinCheckpointApi:
    _STATUS_REPARSE = 0xC000050B
    _STATUS_COLLISION = 0xC0000035
    _STATUS_NOT_A_DIRECTORY = 0xC0000103
    _STATUS_OBJECT_NAME_INVALID = 0xC0000033
    _STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
    _STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
    _STATUS_DIRECTORY_NOT_EMPTY = 0xC0000101
    _OBJ_DONT_REPARSE = 0x40 | 0x1000  # OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE
    _SYNC_OPEN_REPARSE = 0x20 | 0x00200000  # FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT
    _SHARE_ALL = 0x1 | 0x2 | 0x4

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Windows checkpoint API unavailable")
        import ctypes
        from ctypes import wintypes as w

        self.c, self.w = ctypes, w
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.n = ctypes.WinDLL("ntdll", use_last_error=True)
        self.a = ctypes.WinDLL("advapi32", use_last_error=True)

        class Unicode(ctypes.Structure):
            _fields_ = [
                ("Length", w.USHORT),
                ("MaximumLength", w.USHORT),
                ("Buffer", ctypes.c_void_p),
            ]

        class ObjAttr(ctypes.Structure):
            _fields_ = [
                ("Length", w.ULONG),
                ("RootDirectory", w.HANDLE),
                ("ObjectName", ctypes.POINTER(Unicode)),
                ("Attributes", w.ULONG),
                ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p),
            ]

        class IoStatus(ctypes.Structure):
            _fields_ = [("Status", ctypes.c_size_t), ("Information", ctypes.c_size_t)]

        class Standard(ctypes.Structure):
            _fields_ = [
                ("AllocationSize", ctypes.c_int64),
                ("EndOfFile", ctypes.c_int64),
                ("NumberOfLinks", w.DWORD),
                ("DeletePending", w.BOOLEAN),
                ("Directory", w.BOOLEAN),
            ]

        class Basic(ctypes.Structure):
            _fields_ = [
                ("CreationTime", ctypes.c_int64),
                ("LastAccessTime", ctypes.c_int64),
                ("LastWriteTime", ctypes.c_int64),
                ("ChangeTime", ctypes.c_int64),
                ("FileAttributes", w.DWORD),
            ]

        class AttrTag(ctypes.Structure):
            _fields_ = [("FileAttributes", w.DWORD), ("ReparseTag", w.DWORD)]

        class FileIdInfo(ctypes.Structure):
            _fields_ = [
                ("VolumeSerialNumber", ctypes.c_uint64),
                ("FileId", ctypes.c_ubyte * 16),
            ]

        class RenameInfo(ctypes.Structure):
            _fields_ = [
                ("ReplaceIfExists", w.BOOLEAN),
                ("RootDirectory", w.HANDLE),
                ("FileNameLength", w.DWORD),
                ("FileName", w.WCHAR * 1),
            ]

        class Overlapped(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", w.DWORD),
                ("OffsetHigh", w.DWORD),
                ("hEvent", w.HANDLE),
            ]

        self.Unicode, self.ObjAttr, self.IoStatus = Unicode, ObjAttr, IoStatus
        self.Standard, self.Basic, self.AttrTag = Standard, Basic, AttrTag
        self.FileIdInfo, self.RenameInfo, self.Overlapped = FileIdInfo, RenameInfo, Overlapped

        self.k.CreateFileW.argtypes = (
            w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE,
        )
        self.k.CreateFileW.restype = w.HANDLE
        self.k.GetFileType.argtypes = (w.HANDLE,)
        self.k.GetFileType.restype = w.DWORD
        self.k.GetFileInformationByHandleEx.argtypes = (
            w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
        )
        self.k.GetFileInformationByHandleEx.restype = w.BOOL
        self.k.SetFileInformationByHandle.argtypes = (
            w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
        )
        self.k.SetFileInformationByHandle.restype = w.BOOL
        self.k.ReadFile.argtypes = (
            w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p,
        )
        self.k.ReadFile.restype = w.BOOL
        self.k.WriteFile.argtypes = (
            w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p,
        )
        self.k.WriteFile.restype = w.BOOL
        self.k.FlushFileBuffers.argtypes = (w.HANDLE,)
        self.k.FlushFileBuffers.restype = w.BOOL
        self.k.LockFileEx.argtypes = (
            w.HANDLE, w.DWORD, w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(Overlapped),
        )
        self.k.LockFileEx.restype = w.BOOL
        self.k.UnlockFileEx.argtypes = (
            w.HANDLE, w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(Overlapped),
        )
        self.k.UnlockFileEx.restype = w.BOOL
        self.k.CloseHandle.argtypes = (w.HANDLE,)
        self.k.CloseHandle.restype = w.BOOL

        self.n.NtCreateFile.argtypes = (
            ctypes.POINTER(w.HANDLE), w.DWORD, ctypes.POINTER(ObjAttr),
            ctypes.POINTER(IoStatus), ctypes.c_void_p, w.DWORD, w.DWORD,
            w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD,
        )
        self.n.NtCreateFile.restype = ctypes.c_long
        self.n.NtSetInformationFile.argtypes = (
            w.HANDLE, ctypes.POINTER(IoStatus), ctypes.c_void_p, w.ULONG, w.ULONG,
        )
        self.n.NtSetInformationFile.restype = ctypes.c_long
        self.n.RtlNtStatusToDosError.argtypes = (w.ULONG,)
        self.n.RtlNtStatusToDosError.restype = w.ULONG
        self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
            w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD),
        )
        self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = w.BOOL
        self.k.LocalFree.argtypes = (ctypes.c_void_p,)
        self.k.LocalFree.restype = ctypes.c_void_p

    def close(self, handle: int | None) -> None:
        if handle is not None:
            self.k.CloseHandle(handle)

    def _info(self, handle: int, info_class: int, kind):
        val = kind()
        if not self.k.GetFileInformationByHandleEx(
            handle, info_class, self.c.byref(val), self.c.sizeof(val)
        ):
            raise OSError(self.c.get_last_error(), "file info failed")
        return val

    def fstat(self, handle: int) -> WinStat:
        tag = self._info(handle, 9, self.AttrTag)
        std = self._info(handle, 1, self.Standard)
        basic = self._info(handle, 0, self.Basic)
        fid = self._info(handle, 18, self.FileIdInfo)
        ftype = int(self.k.GetFileType(handle))
        attrs = int(tag.FileAttributes)
        is_reparse = bool(attrs & _REPARSE_ATTR or int(tag.ReparseTag))
        is_dir = bool(std.Directory)
        if is_reparse:
            mode = stat.S_IFLNK | 0o777
        elif is_dir:
            mode = stat.S_IFDIR | 0o700
        elif ftype == 1:
            perm = 0o444 if (attrs & _READONLY_ATTR) else 0o666
            mode = stat.S_IFREG | perm
        else:
            mode = stat.S_IFCHR
        dev = int(fid.VolumeSerialNumber)
        ino = int.from_bytes(bytes(fid.FileId), "little")
        return WinStat(
            st_dev=dev,
            st_ino=ino,
            st_size=int(std.EndOfFile),
            st_mode=mode,
            st_nlink=int(std.NumberOfLinks),
            st_uid=0,
            st_mtime_ns=_ticks_to_ns(int(basic.LastWriteTime)),
            st_ctime_ns=_ticks_to_ns(int(basic.ChangeTime)),
            attributes=attrs,
            is_reparse=is_reparse,
            delete_pending=bool(std.DeletePending),
        )

    def open_drive_root(self, anchor: str) -> int:
        # FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
        h = self.k.CreateFileW(
            anchor, 0x1 | 0x20 | 0x80 | 0x100000, self._SHARE_ALL,
            None, 3, 0x02000000 | 0x00200000, None,
        )
        invalid = self.c.c_void_p(-1).value
        if h in (None, 0, invalid):
            raise OSError(self.c.get_last_error(), "drive root open failed")
        return int(h)

    def nt_open(
        self,
        parent: int,
        name: str,
        *,
        access: int,
        disposition: int,
        options: int,
        file_attrs: int = _NORMAL_ATTR,
        allow_reparse_open: bool = True,
        private: bool = False,
    ) -> int:
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
            raise OSError(errno.EINVAL, "invalid component")
        encoded = name.encode("utf-16-le")
        if len(encoded) > 510:
            raise OSError(errno.ENAMETOOLONG, "component too long")
        text = self.c.create_unicode_buffer(name)
        counted = self.Unicode(len(encoded), len(encoded) + 2, self.c.cast(text, self.c.c_void_p))
        obj_flags = 0x40 if allow_reparse_open else self._OBJ_DONT_REPARSE
        descriptor = self.c.c_void_p()
        if private:
            # A created object never inherits the parent's ACL: protected DACL, owner
            # is this user, full access for this user, SYSTEM and Administrators only.
            sid = _private_fs().api._current_sid()
            sddl = f"O:{sid}D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;{sid})"
            if not self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, self.c.byref(descriptor), None
            ):
                raise OSError(errno.EACCES, f"private descriptor failed ({self.c.get_last_error()})")
        try:
            attr = self.ObjAttr(
                self.c.sizeof(self.ObjAttr), parent, self.c.pointer(counted),
                obj_flags, descriptor.value, None,
            )
            io, result = self.IoStatus(), self.w.HANDLE()
            status = self.n.NtCreateFile(
                self.c.byref(result), access, self.c.byref(attr), self.c.byref(io),
                None, file_attrs, self._SHARE_ALL, disposition,
                options | self._SYNC_OPEN_REPARSE, None, 0,
            )
        finally:
            if descriptor.value:
                self.k.LocalFree(descriptor)
        if status >= 0:
            return int(result.value)
        code = status & 0xFFFFFFFF
        if code in (self._STATUS_OBJECT_NAME_NOT_FOUND, self._STATUS_OBJECT_PATH_NOT_FOUND):
            raise FileNotFoundError(errno.ENOENT, "not found", name)
        if code == self._STATUS_COLLISION:
            raise FileExistsError(errno.EEXIST, "exists", name)
        if code == self._STATUS_NOT_A_DIRECTORY:
            raise NotADirectoryError(errno.ENOTDIR, "not a directory", name)
        if code == self._STATUS_REPARSE:
            raise OSError(errno.ELOOP, "reparse point", name)
        dos = int(self.n.RtlNtStatusToDosError(code))
        if dos in (2, 3):
            raise FileNotFoundError(errno.ENOENT, "not found", name)
        if dos in (80, 183):
            raise FileExistsError(errno.EEXIST, "exists", name)
        raise OSError(errno.EIO, f"NtCreateFile failed ({code:#x}, winerr={dos})", name)

    def read_up_to(self, handle: int, limit: int) -> bytes:
        chunks: list[bytes] = []
        remaining = limit
        buf_size = min(max(limit, 1), 1 << 20)
        buf = self.c.create_string_buffer(buf_size)
        while remaining > 0:
            want = min(remaining, buf_size)
            got = self.w.DWORD()
            if not self.k.ReadFile(handle, buf, want, self.c.byref(got), None):
                err = self.c.get_last_error()
                if err == 38:  # ERROR_HANDLE_EOF
                    break
                raise OSError(errno.EIO, f"ReadFile failed ({err})")
            if not got.value:
                break
            chunks.append(self.c.string_at(buf, got.value))
            remaining -= int(got.value)
        return b"".join(chunks)

    def write_all(self, handle: int, data: bytes) -> None:
        view = memoryview(data)
        offset = 0
        total = len(data)
        while offset < total:
            chunk = bytes(view[offset:offset + (1 << 20)])
            written = self.w.DWORD()
            if not self.k.WriteFile(handle, chunk, len(chunk), self.c.byref(written), None) or not written.value:
                raise OSError(errno.EIO, f"WriteFile failed ({self.c.get_last_error()})")
            offset += int(written.value)

    def flush(self, handle: int) -> None:
        if not self.k.FlushFileBuffers(handle):
            raise OSError(errno.EIO, f"FlushFileBuffers failed ({self.c.get_last_error()})")

    def set_readonly(self, handle: int, readonly: bool) -> None:
        basic = self._info(handle, 0, self.Basic)
        attrs = int(basic.FileAttributes)
        if readonly:
            attrs = (attrs & ~_NORMAL_ATTR) | _READONLY_ATTR
        else:
            attrs = attrs & ~_READONLY_ATTR
            if not attrs:
                attrs = _NORMAL_ATTR
        basic.FileAttributes = attrs
        if not self.k.SetFileInformationByHandle(handle, 0, self.c.byref(basic), self.c.sizeof(basic)):
            raise OSError(errno.EIO, f"SetFileInformationByHandle(Basic) failed ({self.c.get_last_error()})")

    def rename_handle(self, handle: int, dst_dir: int, new_name: str, *, replace: bool) -> None:
        encoded = new_name.encode("utf-16-le")
        size = self.c.sizeof(self.RenameInfo) + len(encoded)
        buf = self.c.create_string_buffer(size)
        info = self.c.cast(buf, self.c.POINTER(self.RenameInfo)).contents
        info.ReplaceIfExists = 1 if replace else 0
        info.RootDirectory = dst_dir
        info.FileNameLength = len(encoded)
        self.c.memmove(
            self.c.addressof(buf) + self.RenameInfo.FileName.offset,
            encoded, len(encoded),
        )
        io = self.IoStatus()
        status = self.n.NtSetInformationFile(handle, self.c.byref(io), buf, size, 10)
        if status < 0:
            code = status & 0xFFFFFFFF
            if code == self._STATUS_COLLISION:
                raise FileExistsError(errno.EEXIST, "exists", new_name)
            dos = int(self.n.RtlNtStatusToDosError(code))
            if dos in (80, 183):
                raise FileExistsError(errno.EEXIST, "exists", new_name)
            raise OSError(errno.EIO, f"NtSetInformationFile(Rename) failed ({code:#x}, winerr={dos})")

    def delete_handle(self, handle: int) -> None:
        # Try POSIX-semantics immediate unlink (FileDispositionInformationEx = 64, Flags = 0x3)
        flags = self.w.DWORD(0x1 | 0x2)
        io = self.IoStatus()
        status = self.n.NtSetInformationFile(
            handle, self.c.byref(io), self.c.byref(flags), self.c.sizeof(flags), 64
        )
        if status >= 0:
            return
        flag = self.w.BOOLEAN(1)
        if not self.k.SetFileInformationByHandle(handle, 4, self.c.byref(flag), self.c.sizeof(flag)):
            err = self.c.get_last_error()
            if err == 145:
                raise OSError(errno.ENOTEMPTY, "directory not empty")
            raise OSError(errno.EIO, f"delete failed ({err})")

    def listdir(self, dir_handle: int) -> list[str]:
        class DirectoryInfo(self.c.Structure):
            _fields_ = [
                ("NextEntryOffset", self.w.DWORD),
                ("FileIndex", self.w.DWORD),
                ("CreationTime", self.c.c_int64),
                ("LastAccessTime", self.c.c_int64),
                ("LastWriteTime", self.c.c_int64),
                ("ChangeTime", self.c.c_int64),
                ("EndOfFile", self.c.c_int64),
                ("AllocationSize", self.c.c_int64),
                ("FileAttributes", self.w.DWORD),
                ("FileNameLength", self.w.DWORD),
                ("EaSize", self.w.DWORD),
                ("ShortNameLength", self.c.c_byte),
                ("ShortName", self.w.WCHAR * 12),
                ("FileId", self.c.c_int64),
                ("FileName", self.w.WCHAR * 1),
            ]

        names: list[str] = []
        buf = self.c.create_string_buffer(64 * 1024)
        first = True
        while True:
            cls_id = 11 if first else 10
            first = False
            if not self.k.GetFileInformationByHandleEx(dir_handle, cls_id, buf, len(buf)):
                err = self.c.get_last_error()
                if err == 18:
                    break
                raise OSError(errno.EIO, f"directory scan failed ({err})")
            offset = 0
            while True:
                rec = DirectoryInfo.from_buffer(buf, offset)
                name = self.c.wstring_at(
                    self.c.addressof(buf) + offset + DirectoryInfo.FileName.offset,
                    rec.FileNameLength // self.c.sizeof(self.w.WCHAR),
                )
                if name not in (".", ".."):
                    names.append(name)
                if not rec.NextEntryOffset:
                    break
                offset += rec.NextEntryOffset
        return names

    def lock_exclusive(self, handle: int) -> None:
        ov = self.Overlapped()
        if not self.k.LockFileEx(handle, 0x2, 0, 1, 0, self.c.byref(ov)):
            raise OSError(errno.EIO, f"LockFileEx failed ({self.c.get_last_error()})")

    def unlock(self, handle: int) -> None:
        ov = self.Overlapped()
        self.k.UnlockFileEx(handle, 0, 1, 0, self.c.byref(ov))


@lru_cache(maxsize=1)
def api() -> _WinCheckpointApi:
    return _WinCheckpointApi()


@lru_cache(maxsize=1)
def _private_fs():
    from .checkpoint_windows_fs import WindowsHistoryFs

    return WindowsHistoryFs()


def verify_private_handle(handle: int) -> None:
    """Refuse (OSError) unless ``WindowsHistoryFs.verify_private_acl`` accepts the object.

    The handle needs READ_CONTROL. Accepted: owned by this user, protected DACL whose
    allow-only ACEs name this user, SYSTEM or Administrators; nothing inherited.
    """
    from .checkpoint_windows_fs import HeldHandle

    fs = _private_fs()
    fs.verify_private_acl(HeldHandle(fs.api, handle, fs.api.stamp(handle)))


def close_handle(handle: int | None) -> None:
    api().close(handle)


def fstat_handle(handle: int) -> WinStat:
    return api().fstat(handle)


def listdir_handle(handle: int) -> list[str]:
    return api().listdir(handle)


def open_dir_child(parent: int, name: str, *, create: bool, private: bool = False) -> int | None:
    """Open (or create) one directory; ``private`` creates it with a protected owner-only
    ACL and adds READ_CONTROL so the caller can ``verify_private_handle`` it."""
    a = api()
    # Read/traverse only so existing system ancestors (e.g. C:\Users) open under non-admin tokens.
    dir_access = 0x1 | 0x20 | 0x80 | 0x100000 | (0x20000 if private else 0)
    try:
        h = a.nt_open(parent, name, access=dir_access, disposition=1, options=0x1)
    except FileNotFoundError:
        if not create:
            return None
        with contextlib.suppress(FileExistsError):
            created = a.nt_open(parent, name, access=dir_access, disposition=2, options=0x1,
                                file_attrs=0x10, private=private)
            a.close(created)
        h = a.nt_open(parent, name, access=dir_access, disposition=1, options=0x1)
    try:
        st = a.fstat(h)
        if st.is_reparse or not stat.S_ISDIR(st.st_mode) or st.delete_pending:
            raise OSError(errno.ELOOP if st.is_reparse else errno.ENOTDIR, "invalid directory", name)
        return h
    except BaseException:
        a.close(h)
        raise


def open_dir_path(path: Path, *, create: bool) -> int | None:
    """Walk from the drive root handle-by-handle without following reparse points."""
    if not path.is_absolute() or not path.drive or str(path) != os.path.normpath(str(path)):
        raise OSError(errno.EINVAL, "invalid absolute path")
    anchor = path.drive.upper() + "\\"
    if path == Path(anchor):
        raise OSError(errno.EINVAL, "drive root refused")
    a = api()
    cur = a.open_drive_root(anchor)
    try:
        root_st = a.fstat(cur)
        if root_st.is_reparse or not stat.S_ISDIR(root_st.st_mode):
            raise OSError(errno.ENOTDIR, "invalid drive root")
        for part in path.parts[1:]:
            if part in ("", ".", ".."):
                raise OSError(errno.EINVAL, "invalid path part")
            nxt = open_dir_child(cur, part, create=create)
            if nxt is None:
                a.close(cur)
                return None
            a.close(cur)
            cur = nxt
        return cur
    except BaseException:
        a.close(cur)
        raise


def stat_child(parent: int, name: str) -> WinStat:
    a = api()
    h = a.nt_open(parent, name, access=0x80 | 0x100000, disposition=1, options=0)
    try:
        return a.fstat(h)
    finally:
        a.close(h)


def open_lock_file_in_dir(dir_handle: int, name: str = "history.lock") -> int:
    a = api()
    # GENERIC_READ | GENERIC_WRITE | SYNCHRONIZE (0x80000000 | 0x40000000 | 0x100000)
    access = 0x80000000 | 0x40000000 | 0x100000
    # FILE_OPEN_IF = 3, FILE_NON_DIRECTORY_FILE = 0x40
    return a.nt_open(dir_handle, name, access=access, disposition=3, options=0x40)


@contextlib.contextmanager
def win_locked(directory: Path, held_map: dict, refusal_cls: type[Exception]):
    directory = Path(directory)
    try:
        dir_h = open_dir_path(directory, create=True)
    except OSError as exc:
        raise refusal_cls("history_store_changed") from exc
    if dir_h is None:
        raise refusal_cls("history_store_changed")
    a = api()
    lock_h = None
    acquired = False
    try:
        identity = a.fstat(dir_h)
        path_key = str(directory.absolute())
        key = (path_key, *stat_file_ids(identity))
        if any(other[0] == path_key and other != key for other in held_map):
            raise refusal_cls("history_store_changed")
        if key in held_map:
            if is_reparse_or_link(directory):
                raise refusal_cls("history_store_changed")
            try:
                cur_os = os.stat(directory, follow_symlinks=False)
            except OSError as exc:
                raise refusal_cls("history_store_changed") from exc
            if not stat.S_ISDIR(cur_os.st_mode) or stat_file_ids(cur_os) != key[1:]:
                raise refusal_cls("history_store_changed")
            held_map[key] += 1
            try:
                yield
            finally:
                held_map[key] -= 1
            return
        try:
            lock_h = open_lock_file_in_dir(dir_h, "history.lock")
        except OSError as exc:
            raise refusal_cls("history_lock_invalid") from exc
        lock_info = a.fstat(lock_h)
        if lock_info.is_reparse or not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
            raise refusal_cls("history_lock_invalid")
        a.lock_exclusive(lock_h)
        acquired = True
        if is_reparse_or_link(directory):
            raise refusal_cls("history_store_changed")
        try:
            cur_os = os.stat(directory, follow_symlinks=False)
            named_lock = stat_child(dir_h, "history.lock")
        except OSError as exc:
            raise refusal_cls("history_store_changed") from exc
        if (
            not stat.S_ISDIR(cur_os.st_mode)
            or stat_file_ids(cur_os) != key[1:]
            or named_lock.is_reparse
            or (named_lock.st_dev, named_lock.st_ino) != (lock_info.st_dev, lock_info.st_ino)
        ):
            raise refusal_cls("history_store_changed")
        held_map[key] = 1
        try:
            yield
        finally:
            held_map.pop(key, None)
    finally:
        if acquired and lock_h is not None:
            a.unlock(lock_h)
        if lock_h is not None:
            a.close(lock_h)
        a.close(dir_h)


@contextlib.contextmanager
def win_parent_fd(root: Path, target: Path, identity: tuple, *, create: bool, refusal_cls: type[Exception]):
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise refusal_cls("outside_scope") from exc
    if not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
        raise refusal_cls("outside_scope")
    try:
        cur = open_dir_path(root, create=False)
    except OSError as exc:
        raise refusal_cls("path_changed") from exc
    if cur is None:
        raise refusal_cls("path_changed")
    a = api()
    opened = [cur]
    try:
        info = a.fstat(cur)
        if stat_file_ids(info) != identity:
            raise refusal_cls("root_changed")
        for part in relative.parts[:-1]:
            nxt = open_dir_child(cur, part, create=create)
            if nxt is None:
                raise refusal_cls("path_changed")
            opened.append(nxt)
            cur = nxt
        yield cur, relative.parts[-1]
    except refusal_cls:
        raise
    except OSError as exc:
        raise refusal_cls("path_changed") from exc
    finally:
        for h in reversed(opened):
            a.close(h)


def win_state(
    parent: int,
    name: str,
    *,
    max_bytes: int,
    max_capture_bytes: int,
    refusal_cls: type[Exception],
    expected_dev: int | str | None = None,
    single_link: bool = False,
) -> tuple[bool, str, int, int, bytes]:
    if type(max_bytes) is not int or max_bytes < 0 or max_bytes > max_capture_bytes:
        raise refusal_cls("checkpoint_too_large")
    a = api()
    empty_sha = hashlib.sha256(b"").hexdigest()
    try:
        # FILE_READ_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE
        h = a.nt_open(parent, name, access=0x1 | 0x80 | 0x100000, disposition=1, options=0)
    except FileNotFoundError:
        return False, empty_sha, 0, 0, b""
    try:
        info = a.fstat(h)
        if info.is_reparse or not stat.S_ISREG(info.st_mode) or info.delete_pending:
            raise refusal_cls("not_a_file")
        if expected_dev is not None and stat_file_ids(info)[0] != expected_dev:
            raise refusal_cls("different_device")
        if single_link and info.st_nlink != 1:
            raise refusal_cls("hard_link_excluded")
        if info.st_size > max_bytes:
            raise refusal_cls("changed_since_checkpoint")
        data = a.read_up_to(h, max_bytes + 1)
        if len(data) > max_bytes:
            raise refusal_cls("changed_since_checkpoint")
        after = a.fstat(h)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ):
            raise refusal_cls("changed_since_checkpoint")
        return True, hashlib.sha256(data).hexdigest(), len(data), stat.S_IMODE(info.st_mode), data
    finally:
        a.close(h)


def _clear_existing_target_readonly(parent: int, name: str) -> None:
    a = api()
    try:
        # FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES | SYNCHRONIZE
        existing = a.nt_open(parent, name, access=0x80 | 0x100 | 0x100000, disposition=1, options=0)
    except FileNotFoundError:
        return
    try:
        st = a.fstat(existing)
        if st.is_reparse or not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EPERM, "refusing to overwrite non-regular target", name)
        if st.attributes & _READONLY_ATTR:
            a.set_readonly(existing, False)
    finally:
        a.close(existing)


def win_replace(parent: int, name: str, data: bytes, mode: int) -> None:
    a = api()
    temp = f".nerva-history-{secrets.token_hex(12)}"
    # GENERIC_READ | GENERIC_WRITE | DELETE | SYNCHRONIZE
    access = 0x80000000 | 0x40000000 | 0x10000 | 0x100000
    h = a.nt_open(parent, temp, access=access, disposition=2, options=0x40)
    replaced = False
    try:
        a.write_all(h, data)
        a.flush(h)
        if (mode & 0o200) == 0:
            a.set_readonly(h, True)
        _clear_existing_target_readonly(parent, name)
        a.rename_handle(h, parent, name, replace=True)
        replaced = True
    finally:
        if not replaced:
            with contextlib.suppress(OSError):
                a.set_readonly(h, False)
                a.delete_handle(h)
        a.close(h)


def win_unlink_at(name: str, *, dir_fd: int) -> None:
    a = api()
    # DELETE | FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES | SYNCHRONIZE
    h = a.nt_open(dir_fd, name, access=0x10000 | 0x80 | 0x100 | 0x100000, disposition=1, options=0x40)
    try:
        st = a.fstat(h)
        if st.is_reparse or not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EPERM, "not a regular file", name)
        if st.attributes & _READONLY_ATTR:
            a.set_readonly(h, False)
        a.delete_handle(h)
    finally:
        a.close(h)


def win_rmdir_at(name: str, *, dir_fd: int) -> None:
    a = api()
    # DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE, FILE_DIRECTORY_FILE = 0x1
    h = a.nt_open(dir_fd, name, access=0x10000 | 0x80 | 0x100000, disposition=1, options=0x1)
    try:
        st = a.fstat(h)
        if st.is_reparse or not stat.S_ISDIR(st.st_mode):
            raise OSError(errno.ENOTDIR, "not a directory", name)
        a.delete_handle(h)
    finally:
        a.close(h)


def win_rename_at(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int, replace: bool = False) -> None:
    a = api()
    # DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
    h = a.nt_open(src_dir_fd, src, access=0x10000 | 0x80 | 0x100000, disposition=1, options=0x40)
    try:
        st = a.fstat(h)
        if st.is_reparse or not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EPERM, "not a regular file", src)
        a.rename_handle(h, dst_dir_fd, dst, replace=replace)
    finally:
        a.close(h)


def win_read_payload_file(
    parent: int, name: str, *, cap: int, fingerprint_fn: Callable[[WinStat], dict], refusal_cls: type[Exception]
) -> tuple[bytes, WinStat] | None:
    a = api()
    try:
        # FILE_READ_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE
        h = a.nt_open(parent, name, access=0x1 | 0x80 | 0x20000 | 0x100000, disposition=1, options=0)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise refusal_cls("asset_invalid") from exc
    try:
        before = a.fstat(h)
        if before.is_reparse or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.delete_pending:
            raise refusal_cls("asset_invalid")
        # Payload assets are owner-private, like the POSIX 0o600 / owner check.
        verify_private_handle(h)
        if before.st_size > cap or before.st_size < 0:
            raise refusal_cls("asset_too_large")
        data = a.read_up_to(h, before.st_size + 1)
        after = a.fstat(h)
        if len(data) != before.st_size or fingerprint_fn(before) != fingerprint_fn(after):
            raise refusal_cls("asset_changed")
        return data, after
    except refusal_cls:
        raise
    except OSError as exc:
        raise refusal_cls("asset_invalid") from exc
    finally:
        a.close(h)


def win_install_payload_file(
    parent: int,
    name: str,
    data: bytes,
    *,
    cap: int,
    fingerprint_fn: Callable[[WinStat], dict],
    refusal_cls: type[Exception],
) -> WinStat:
    if len(data) > cap:
        raise refusal_cls("asset_too_large")
    previous = win_read_payload_file(
        parent, name, cap=cap, fingerprint_fn=fingerprint_fn, refusal_cls=refusal_cls
    )
    if previous is not None:
        if previous[0] != data:
            raise refusal_cls("asset_conflict")
        return previous[1]
    a = api()
    temporary = ".nerva-payload-" + secrets.token_hex(16)
    access = 0x80000000 | 0x40000000 | 0x10000 | 0x100000
    try:
        h = a.nt_open(parent, temporary, access=access, disposition=2, options=0x40, private=True)
    except OSError as exc:
        raise refusal_cls("asset_write_failed") from exc
    published = False
    try:
        a.write_all(h, data)
        a.flush(h)
        try:
            a.rename_handle(h, parent, name, replace=False)
            published = True
        except FileExistsError:
            pass
    except OSError as exc:
        raise refusal_cls("asset_write_failed") from exc
    finally:
        if not published:
            with contextlib.suppress(OSError):
                a.delete_handle(h)
        a.close(h)
    installed = win_read_payload_file(
        parent, name, cap=cap, fingerprint_fn=fingerprint_fn, refusal_cls=refusal_cls
    )
    if installed is None or installed[0] != data:
        raise refusal_cls("asset_conflict")
    return installed[1]
