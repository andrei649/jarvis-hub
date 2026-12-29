"""Handle-relative Windows NTFS implementation for ``agents.core.file_browser``.

Uses ``NtCreateFile`` with ``RootDirectory`` and ``OBJ_DONT_REPARSE`` so every component
walk, read, directory listing, exclusive create, atomic no-overwrite publish/rename, and
governed delete stays pinned to verified directory handles without following symlinks or
NTFS junctions. Imports no Windows DLL until called on ``win32``.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import time
import uuid
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

_EPOCH_100NS = 116_444_736_000_000_000  # 1601-01-01 -> 1970-01-01 in 100ns ticks
_REPARSE_ATTR = 0x400
_DIR_ATTR = 0x10


def _mtime_ns_from_100ns(ticks: int) -> int:
    return (int(ticks) - _EPOCH_100NS) * 100


class _WinBrowserApi:
    _STATUS_REPARSE = 0xC000050B
    _STATUS_COLLISION = 0xC0000035
    _STATUS_NOT_A_DIRECTORY = 0xC0000103
    _STATUS_DIRECTORY_NOT_EMPTY = 0xC0000101
    _STATUS_OBJECT_NAME_INVALID = 0xC0000033
    _OBJ_DONT_REPARSE = 0x40 | 0x1000  # OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE
    _SYNC_OPEN_REPARSE = 0x20 | 0x00200000  # FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT
    _SHARE_ALL = 0x1 | 0x2 | 0x4

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Windows file browser API unavailable")
        import ctypes
        from ctypes import wintypes as w

        self.c, self.w = ctypes, w
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.n = ctypes.WinDLL("ntdll", use_last_error=True)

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
                ("ReplaceIfExists", w.DWORD),
                ("RootDirectory", w.HANDLE),
                ("FileNameLength", w.DWORD),
                ("FileName", w.WCHAR * 1),
            ]

        self.Unicode, self.ObjAttr, self.IoStatus = Unicode, ObjAttr, IoStatus
        self.Standard, self.Basic, self.AttrTag = Standard, Basic, AttrTag
        self.FileIdInfo, self.RenameInfo = FileIdInfo, RenameInfo

        self.k.CreateFileW.argtypes = (
            w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE
        )
        self.k.CreateFileW.restype = w.HANDLE
        self.k.GetFileType.argtypes = (w.HANDLE,)
        self.k.GetFileType.restype = w.DWORD
        self.k.GetFileInformationByHandleEx.argtypes = (
            w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD
        )
        self.k.GetFileInformationByHandleEx.restype = w.BOOL
        self.k.SetFileInformationByHandle.argtypes = (
            w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD
        )
        self.k.SetFileInformationByHandle.restype = w.BOOL
        self.k.WriteFile.argtypes = (
            w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p
        )
        self.k.WriteFile.restype = w.BOOL
        self.k.FlushFileBuffers.argtypes = (w.HANDLE,)
        self.k.FlushFileBuffers.restype = w.BOOL
        self.k.CloseHandle.argtypes = (w.HANDLE,)
        self.k.CloseHandle.restype = w.BOOL

        self.n.NtCreateFile.argtypes = (
            ctypes.POINTER(w.HANDLE), w.DWORD, ctypes.POINTER(ObjAttr),
            ctypes.POINTER(IoStatus), ctypes.c_void_p, w.DWORD, w.DWORD,
            w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD,
        )
        self.n.NtCreateFile.restype = ctypes.c_long
        self.n.NtSetInformationFile.argtypes = (
            w.HANDLE, ctypes.POINTER(IoStatus), ctypes.c_void_p, w.ULONG, w.ULONG
        )
        self.n.NtSetInformationFile.restype = ctypes.c_long
        self.n.RtlNtStatusToDosError.argtypes = (w.ULONG,)
        self.n.RtlNtStatusToDosError.restype = w.ULONG

    def close(self, handle: int | None) -> None:
        if handle is not None:
            self.k.CloseHandle(handle)

    def info(self, handle: int, info_class: int, kind):
        value = kind()
        if not self.k.GetFileInformationByHandleEx(
            handle, info_class, self.c.byref(value), self.c.sizeof(value)
        ):
            raise OSError(self.c.get_last_error(), "file info failed")
        return value

    def stamp(self, handle: int) -> dict[str, Any]:
        tag = self.info(handle, 9, self.AttrTag)
        std = self.info(handle, 1, self.Standard)
        basic = self.info(handle, 0, self.Basic)
        fid = self.info(handle, 18, self.FileIdInfo)
        ftype = int(self.k.GetFileType(handle))
        attrs = int(tag.FileAttributes)
        is_reparse = bool(attrs & _REPARSE_ATTR or int(tag.ReparseTag))
        is_dir = bool(std.Directory)
        if is_reparse:
            kind = "link"
        elif is_dir:
            kind = "dir"
        elif ftype == 1:  # FILE_TYPE_DISK
            kind = "file"
        else:
            kind = "other"
        mtime_ns = _mtime_ns_from_100ns(int(basic.LastWriteTime))
        return {
            "kind": kind,
            "is_reparse": is_reparse,
            "is_dir": is_dir,
            "size": int(std.EndOfFile),
            "links": int(std.NumberOfLinks),
            "delete_pending": bool(std.DeletePending),
            "mtime_ns": mtime_ns,
            "mtime": mtime_ns / 1_000_000_000.0,
            "dev": int(fid.VolumeSerialNumber),
            "ino": bytes(fid.FileId).hex(),
        }

    def open_root_handle(self, path: Path) -> tuple[int, int]:
        from agents.core.file_browser import FileBrowserError

        # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        handle = self.k.CreateFileW(
            str(path), 0x1 | 0x80 | 0x100000, self._SHARE_ALL,
            None, 3, 0x02000000 | 0x00200000, None,
        )
        invalid = self.c.c_void_p(-1).value
        if handle in (None, 0, invalid):
            raise FileBrowserError("unknown_root")
        try:
            st = self.stamp(handle)
            if st["is_reparse"] or not st["is_dir"] or st["delete_pending"]:
                raise FileBrowserError("unknown_root")
            return handle, st["dev"]
        except BaseException:
            self.close(handle)
            raise

    def nt_open(
        self,
        parent: int,
        name: str,
        *,
        access: int,
        share: int,
        disposition: int,
        options: int,
        allow_reparse_open: bool = False,
    ) -> int:
        from agents.core.file_browser import FileBrowserError

        encoded = name.encode("utf-16-le")
        if len(encoded) > 510:
            raise FileBrowserError("bad_name")
        text = self.c.create_unicode_buffer(name)
        counted = self.Unicode(len(encoded), len(encoded) + 2, self.c.cast(text, self.c.c_void_p))
        obj_flags = 0x40 if allow_reparse_open else self._OBJ_DONT_REPARSE
        attr = self.ObjAttr(
            self.c.sizeof(self.ObjAttr), parent, self.c.pointer(counted),
            obj_flags, None, None,
        )
        io, result = self.IoStatus(), self.w.HANDLE()
        status = self.n.NtCreateFile(
            self.c.byref(result), access, self.c.byref(attr), self.c.byref(io),
            None, 0x80, share, disposition, options | self._SYNC_OPEN_REPARSE, None, 0,
        )
        if status >= 0:
            return result.value
        code = status & 0xFFFFFFFF
        if code == self._STATUS_REPARSE:
            raise FileBrowserError("symlink")
        if code == self._STATUS_COLLISION:
            raise FileBrowserError("exists")
        if code == self._STATUS_NOT_A_DIRECTORY:
            raise FileBrowserError("not_a_directory")
        if code == self._STATUS_OBJECT_NAME_INVALID:
            raise FileBrowserError("bad_name")
        dos = int(self.n.RtlNtStatusToDosError(code))
        if dos in (2, 3):
            raise FileBrowserError("not_found")
        if dos in (87, 123, 206):
            raise FileBrowserError("bad_name")
        if dos in (80, 183):
            raise FileBrowserError("exists")
        raise OSError(dos, f"NtCreateFile failed ({code:#x})")

    def iter_directory(self, dir_handle: int):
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

        buf = self.c.create_string_buffer(64 * 1024)
        first = True
        while True:
            # FILE_INFO_BY_HANDLE_CLASS: FileIdBothDirectoryRestartInfo = 11, FileIdBothDirectoryInfo = 10
            cls_id = 11 if first else 10
            first = False
            if not self.k.GetFileInformationByHandleEx(dir_handle, cls_id, buf, len(buf)):
                err = self.c.get_last_error()
                if err == 18:  # ERROR_NO_MORE_FILES
                    break
                raise OSError(err, "directory scan failed")
            offset = 0
            while True:
                rec = DirectoryInfo.from_buffer(buf, offset)
                name = self.c.wstring_at(
                    self.c.addressof(buf) + offset + DirectoryInfo.FileName.offset,
                    rec.FileNameLength // self.c.sizeof(self.w.WCHAR),
                )
                if name not in (".", ".."):
                    yield (
                        name,
                        int(rec.FileAttributes),
                        int(rec.EndOfFile),
                        _mtime_ns_from_100ns(int(rec.LastWriteTime)),
                    )
                if not rec.NextEntryOffset:
                    break
                offset += rec.NextEntryOffset

    def rename_in_dir(self, handle: int, dir_handle: int, new_name: str) -> None:
        from agents.core.file_browser import FileBrowserError

        encoded = new_name.encode("utf-16-le")
        size = self.c.sizeof(self.RenameInfo) + len(encoded)
        buf = self.c.create_string_buffer(size)
        info = self.c.cast(buf, self.c.POINTER(self.RenameInfo)).contents
        info.ReplaceIfExists = 0
        info.RootDirectory = dir_handle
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
                raise FileBrowserError("exists")
            dos = int(self.n.RtlNtStatusToDosError(code))
            if dos in (80, 183):
                raise FileBrowserError("exists")
            raise OSError(dos, f"rename failed ({code:#x})")

    def delete_handle(self, handle: int) -> None:
        from agents.core.file_browser import FileBrowserError

        flag = self.w.BOOLEAN(1)
        if not self.k.SetFileInformationByHandle(handle, 4, self.c.byref(flag), self.c.sizeof(flag)):
            err = self.c.get_last_error()
            if err == 145:  # ERROR_DIR_NOT_EMPTY
                raise FileBrowserError("not_empty")
            raise OSError(err, "delete failed")

    def write_all(self, handle: int, data: bytes) -> None:
        view = memoryview(data)
        offset = 0
        total = len(data)
        while offset < total:
            chunk = bytes(view[offset:offset + (1 << 20)])
            written = self.w.DWORD()
            if not self.k.WriteFile(handle, chunk, len(chunk), self.c.byref(written), None) or not written.value:
                raise OSError(self.c.get_last_error(), "write failed")
            offset += int(written.value)

    def flush(self, handle: int) -> None:
        if not self.k.FlushFileBuffers(handle):
            raise OSError(self.c.get_last_error(), "flush failed")


@lru_cache(maxsize=1)
def _api() -> _WinBrowserApi:
    return _WinBrowserApi()


#: Test seam for mid-walk swap tests on Windows.
_before_step_hook: Callable[[str], None] | None = None


def open_dir_win(root_path: Path, parts: tuple[str, ...]) -> tuple[int, int]:
    from agents.core.file_browser import FileBrowserError

    api = _api()
    dfd, vol = api.open_root_handle(root_path)
    try:
        for part in parts:
            if _before_step_hook is not None:
                _before_step_hook(part)
            try:
                nxt = api.nt_open(
                    dfd, part,
                    access=0x1 | 0x80 | 0x100000,
                    share=api._SHARE_ALL,
                    disposition=1,
                    options=0,
                )
            except FileBrowserError:
                raise
            except OSError:
                raise FileBrowserError("symlink") from None
            try:
                st = api.stamp(nxt)
                if st["is_reparse"] or st["dev"] != vol:
                    raise FileBrowserError("symlink")
                if not st["is_dir"]:
                    raise FileBrowserError("not_a_directory")
            except BaseException:
                api.close(nxt)
                raise
            api.close(dfd)
            dfd = nxt
        return dfd, vol
    except BaseException:
        api.close(dfd)
        raise


def close_dir_win(dfd: int | None) -> None:
    if dfd is not None:
        _api().close(dfd)


def open_file_win(root_path: Path, parts: tuple[str, ...]) -> tuple[int, int, float]:
    """Return ``(crt_fd, size, mtime)`` for a verified regular single-link file."""
    import msvcrt

    from agents.core.file_browser import FileBrowserError

    if not parts:
        raise FileBrowserError("not_a_file")
    api = _api()
    dfd, vol = open_dir_win(root_path, parts[:-1])
    try:
        if _before_step_hook is not None:
            _before_step_hook(parts[-1])
        try:
            handle = api.nt_open(
                dfd, parts[-1],
                access=0x1 | 0x80 | 0x100000,
                share=api._SHARE_ALL,
                disposition=1,
                options=0,
            )
        except FileBrowserError:
            raise
        except OSError:
            raise FileBrowserError("symlink") from None
    finally:
        api.close(dfd)
    try:
        st = api.stamp(handle)
        if st["is_reparse"] or st["dev"] != vol:
            raise FileBrowserError("symlink")
        if st["kind"] != "file" or st["delete_pending"]:
            raise FileBrowserError("not_a_file")
        if st["links"] > 1:
            raise FileBrowserError("hard_link")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        handle = None  # ownership transferred to CRT fd
        return fd, st["size"], st["mtime"]
    except BaseException:
        api.close(handle)
        raise


def _unlink_in_dir(dfd: int, name: str) -> None:
    api = _api()
    with contextlib.suppress(Exception):
        h = api.nt_open(
            dfd, name,
            access=0x10000 | 0x80 | 0x100000,  # DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
            share=api._SHARE_ALL,
            disposition=1,
            options=0,
            allow_reparse_open=True,
        )
        try:
            api.delete_handle(h)
        finally:
            api.close(h)


def list_dir_win(
    root_path: Path,
    parts: tuple[str, ...],
    *,
    denied_fn: Callable[[str], bool],
    max_scan: int,
    max_list: int,
    upload_prefix: str,
    stale_upload_s: int,
) -> tuple[list[dict[str, Any]], int, bool]:
    from agents.core.file_browser import FileBrowserError

    api = _api()
    dfd, vol = open_dir_win(root_path, parts)
    entries: list[dict[str, Any]] = []
    hidden = 0
    seen = 0
    truncated = False
    now = time.time()
    try:
        for name, attrs, size, mtime_ns in api.iter_directory(dfd):
            seen += 1
            if seen > max_scan or len(entries) >= max_list:
                truncated = True
                break
            mtime = mtime_ns / 1_000_000_000.0
            if (
                name.startswith(upload_prefix)
                and not (attrs & (_REPARSE_ATTR | _DIR_ATTR))
                and name.endswith(".part")
                and now - mtime > stale_upload_s
            ):
                _unlink_in_dir(dfd, name)
            if denied_fn(name):
                hidden += 1
                continue
            if attrs & _REPARSE_ATTR:
                kind = "link"
            elif attrs & _DIR_ATTR:
                kind = "dir"
            else:
                kind = "file"
            row: dict[str, Any] = {"name": name, "kind": kind, "modified": mtime}
            if kind == "file":
                row["size"] = size
                with contextlib.suppress(Exception):
                    ch = api.nt_open(
                        dfd, name,
                        access=0x80 | 0x100000,
                        share=api._SHARE_ALL,
                        disposition=1,
                        options=0x40,
                    )
                    try:
                        cst = api.stamp(ch)
                        if cst["links"] > 1 or cst["dev"] != vol:
                            row["hard_link"] = True
                    finally:
                        api.close(ch)
            entries.append(row)
    except FileBrowserError:
        raise
    except OSError:
        raise FileBrowserError("unreadable") from None
    finally:
        api.close(dfd)
    return entries, hidden, truncated


def make_dir_win(root_path: Path, parts: tuple[str, ...], name: str) -> None:
    from agents.core.file_browser import FileBrowserError

    api = _api()
    dfd, _ = open_dir_win(root_path, parts)
    try:
        try:
            child = api.nt_open(
                dfd, name,
                access=0x1 | 0x80 | 0x100000,
                share=api._SHARE_ALL,
                disposition=2,  # FILE_CREATE
                options=0x1,    # FILE_DIRECTORY_FILE
            )
            api.close(child)
        except FileBrowserError:
            raise
        except OSError:
            raise FileBrowserError("unwritable") from None
    finally:
        api.close(dfd)


def _exists_in_dir(dfd: int, name: str) -> bool:
    from agents.core.file_browser import FileBrowserError

    api = _api()
    try:
        h = api.nt_open(
            dfd, name,
            access=0x80 | 0x100000,
            share=api._SHARE_ALL,
            disposition=1,
            options=0,
            allow_reparse_open=True,
        )
        api.close(h)
        return True
    except FileBrowserError as exc:
        return exc.reason != "not_found"
    except OSError:
        return True


class WinUploadBackend:
    """Handle-pinned Windows temporary upload published without overwriting."""

    def __init__(self, root_path: Path, parts: tuple[str, ...], name: str, upload_prefix: str,
                 *, replaces: bool = False) -> None:
        from agents.core.file_browser import FileBrowserError

        self._api = _api()
        self.name = name
        self._tmp = f"{upload_prefix}{uuid.uuid4().hex}.part"
        self._dfd, _ = open_dir_win(root_path, parts)
        self._handle: int | None = None
        self._committed = False
        try:
            if not replaces and _exists_in_dir(self._dfd, name):
                raise FileBrowserError("exists")
            self._handle = self._api.nt_open(
                self._dfd, self._tmp,
                access=0x2 | 0x80 | 0x10000 | 0x100000,  # WRITE | READ_ATTR | DELETE | SYNCHRONIZE
                share=self._api._SHARE_ALL,
                disposition=2,   # FILE_CREATE
                options=0x40,    # FILE_NON_DIRECTORY_FILE
            )
        except FileBrowserError:
            self._api.close(self._dfd)
            self._dfd = None
            raise
        except OSError:
            self._api.close(self._dfd)
            self._dfd = None
            raise FileBrowserError("unwritable") from None

    def write(self, data: bytes) -> None:
        from agents.core.file_browser import FileBrowserError

        if self._handle is None:
            raise FileBrowserError("unwritable")
        try:
            self._api.write_all(self._handle, data)
        except OSError:
            raise FileBrowserError("unwritable") from None

    def flush(self) -> None:
        from agents.core.file_browser import FileBrowserError

        try:
            if self._handle is None:
                raise OSError("closed")
            self._api.flush(self._handle)
        except OSError:
            raise FileBrowserError("unwritable") from None

    def commit(self) -> None:
        from agents.core.file_browser import FileBrowserError

        if self._handle is None or self._dfd is None:
            raise FileBrowserError("unwritable")
        try:
            self._api.flush(self._handle)
            self._api.rename_in_dir(self._handle, self._dfd, self.name)
            self._committed = True
        except FileBrowserError:
            raise
        except OSError:
            raise FileBrowserError("unwritable") from None
        finally:
            self._api.close(self._handle)
            self._handle = None

    def close(self) -> None:
        if self._handle is not None:
            if not self._committed:
                with contextlib.suppress(Exception):
                    self._api.delete_handle(self._handle)
            self._api.close(self._handle)
            self._handle = None
        if self._dfd is not None:
            if not self._committed:
                _unlink_in_dir(self._dfd, self._tmp)
            self._api.close(self._dfd)
            self._dfd = None


def _dir_empty_win(dfd: int, name: str) -> bool:
    api = _api()
    sub = api.nt_open(
        dfd, name,
        access=0x1 | 0x80 | 0x100000,
        share=api._SHARE_ALL,
        disposition=1,
        options=0x1,
    )
    try:
        return next(api.iter_directory(sub), None) is None
    finally:
        api.close(sub)


def target_identity_win(root_path: Path, parts: tuple[str, ...], *, check_empty_dir: bool = False) -> dict[str, Any]:
    from agents.core.file_browser import FileBrowserError, card_id

    if not parts:
        raise FileBrowserError("bad_path")
    api = _api()
    dfd, _ = open_dir_win(root_path, parts[:-1])
    try:
        h = api.nt_open(
            dfd, parts[-1],
            access=0x80 | 0x100000,
            share=api._SHARE_ALL,
            disposition=1,
            options=0,
            allow_reparse_open=True,
        )
        try:
            st = api.stamp(h)
        finally:
            api.close(h)
        if st["kind"] == "other":
            raise FileBrowserError("not_a_file")
        if check_empty_dir and st["kind"] == "dir" and not _dir_empty_win(dfd, parts[-1]):
            raise FileBrowserError("not_empty")
        return {
            "ino": st["ino"],
            "dev": card_id(st["dev"]),
            "size": st["size"],
            "mtime_ns": st["mtime_ns"],
            "kind": st["kind"],
        }
    except FileBrowserError:
        raise
    except OSError:
        raise FileBrowserError("unreadable") from None
    finally:
        api.close(dfd)


def folder_identity_win(root_path: Path, parts: tuple[str, ...]) -> dict[str, Any]:
    """The identity of the folder at ``root/parts…`` (``()`` is the approved folder itself)."""
    from agents.core.file_browser import card_id

    api = _api()
    dfd, _ = open_dir_win(root_path, parts)
    try:
        st = api.stamp(dfd)
        return {"ino": st["ino"], "dev": card_id(st["dev"]), "size": st["size"], "mtime_ns": st["mtime_ns"],
                "kind": st["kind"]}
    finally:
        api.close(dfd)


def move_win(root_path: Path, parts: tuple[str, ...], dest_path: Path, dest_parts: tuple[str, ...], name: str,
             expected: dict[str, Any]) -> None:
    """Rename a checked file or folder into another folder of the same volume; never over anything."""
    from agents.core.file_browser import FileBrowserError, card_id

    api = _api()
    dfd, _ = open_dir_win(root_path, parts[:-1])
    try:
        to, _vol = open_dir_win(dest_path, dest_parts)
        try:
            handle = api.nt_open(dfd, parts[-1], access=0x10000 | 0x80 | 0x100000, share=api._SHARE_ALL,
                                 disposition=1, options=0)
            try:
                st = api.stamp(handle)
                keys = ("ino", "dev", "kind", "mtime_ns") + (("size",) if st["kind"] == "file" else ())
                if not all(card_id(st[k]) == card_id(expected.get(k)) for k in keys):
                    raise FileBrowserError("changed_since_request")
                if _exists_in_dir(to, name):
                    raise FileBrowserError("exists")
                api.rename_in_dir(handle, to, name)
            finally:
                api.close(handle)
        finally:
            api.close(to)
    finally:
        api.close(dfd)


def check_not_exists_in_parent_win(root_path: Path, parts: tuple[str, ...], new_name: str) -> dict[str, Any]:
    """Verify target metadata and ensure *new_name* does not exist in the same parent folder."""
    from agents.core.file_browser import FileBrowserError, card_id

    if not parts:
        raise FileBrowserError("bad_path")
    api = _api()
    dfd, _ = open_dir_win(root_path, parts[:-1])
    try:
        h = api.nt_open(
            dfd, parts[-1],
            access=0x80 | 0x100000,
            share=api._SHARE_ALL,
            disposition=1,
            options=0,
            allow_reparse_open=True,
        )
        try:
            st = api.stamp(h)
        finally:
            api.close(h)
        if st["kind"] == "other":
            raise FileBrowserError("not_a_file")
        if _exists_in_dir(dfd, new_name):
            raise FileBrowserError("exists")
        return {
            "ino": st["ino"],
            "dev": card_id(st["dev"]),
            "size": st["size"],
            "mtime_ns": st["mtime_ns"],
            "kind": st["kind"],
        }
    finally:
        api.close(dfd)


def apply_payload_win(
    root_path: Path,
    parts: tuple[str, ...],
    *,
    op: str,
    kind: str,
    expected_target: dict[str, Any],
    new_name: str | None,
) -> dict[str, Any]:
    from agents.core.file_browser import FileBrowserError, _refused, card_id

    api = _api()
    try:
        dfd, _ = open_dir_win(root_path, parts[:-1])
    except FileBrowserError as exc:
        return _refused("root_changed" if exc.reason == "unknown_root" else exc.reason)
    try:
        try:
            h = api.nt_open(
                dfd, parts[-1],
                access=0x10000 | 0x80 | 0x100000,  # DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
                share=api._SHARE_ALL,
                disposition=1,
                options=0,
                allow_reparse_open=True,
            )
        except FileBrowserError as exc:
            if exc.reason == "not_found":
                return _refused("changed_since_request")
            return _refused(exc.reason)
        try:
            st = api.stamp(h)
            keys = ("ino", "dev", "kind", "mtime_ns") + (("size",) if st["kind"] == "file" else ())
            if not all(card_id(st[k]) == card_id(expected_target.get(k)) for k in keys):
                return _refused("changed_since_request")
            if op == "delete":
                if st["kind"] == "dir" and not _dir_empty_win(dfd, parts[-1]):
                    return _refused("not_empty")
                api.delete_handle(h)
                return {"status": "ok", "kind": kind, "deleted": "/".join(parts)}
            if not new_name:
                return _refused("invalid_payload")
            if _exists_in_dir(dfd, new_name):
                return _refused("exists")
            api.rename_in_dir(h, dfd, new_name)
            return {
                "status": "ok",
                "kind": kind,
                "renamed": "/".join(parts),
                "to": "/".join((*parts[:-1], new_name)),
            }
        finally:
            api.close(h)
    except FileBrowserError as exc:
        return _refused(exc.reason)
    except OSError as exc:
        if exc.errno in {errno.ENOTEMPTY, errno.EEXIST}:
            return _refused("not_empty" if op == "delete" else "exists")
        return {"status": "failed", "reason": "apply_failed"}
    finally:
        api.close(dfd)
