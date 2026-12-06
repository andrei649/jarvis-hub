"""Owner-only local diagnostic report for the H084 /debug chat command."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import stat
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from . import log_tail, support_bundle
from .channels import outbound_safety
from .paths import data_path

logger = logging.getLogger("nerva.diagnostic_commands")

LOG_LINES = 50
MAX_REPORT_BYTES = 512 * 1024
_WITHHELD = "A reply could not be checked before sending, so it was withheld."
_POSIX_OPENAT = (
    os.open in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and bool(getattr(os, "O_DIRECTORY", 0))
    and bool(getattr(os, "O_NOFOLLOW", 0))
)


def _is_supported_platform(*, os_name: str = os.name, posix_openat: bool = _POSIX_OPENAT) -> bool:
    return os_name == "nt" or posix_openat


# Keep the report local only where the kernel can pin its directory and refuse
# symlinks/reparse points for the final directory/file (POSIX openat+O_NOFOLLOW
# or Windows pinned directory handle + protected owner SDDL DACL).
SUPPORTED = _is_supported_platform()


class _ReportUnavailable(RuntimeError):
    """A safe, fixed reason why no report was saved."""


def _report_text(orch) -> str:
    """Build off-loop; the existing log reader and transport gate own redaction."""
    try:
        # read_log() returns a note on a failed redactor, so test its authority
        # directly before rendering a report that might otherwise look complete.
        log_tail._redactor()
    except Exception as exc:
        raise _ReportUnavailable("The secret redactor is unavailable; no report was saved.") from exc

    bundle = support_bundle.build_bundle(orch, now_iso=datetime.now(UTC).isoformat(),
                                         log_lines=LOG_LINES)
    logs = bundle.get("logs") if isinstance(bundle, dict) else None
    if not isinstance(logs, dict) or logs.get("error"):
        raise _ReportUnavailable("The log reader is unavailable; no report was saved.")
    if "secret redactor could not be loaded" in str(logs.get("note", "")).lower():
        raise _ReportUnavailable("The secret redactor is unavailable; no report was saved.")

    raw = support_bundle.render_text(bundle)
    if len(raw.encode("utf-8")) > MAX_REPORT_BYTES:
        raise _ReportUnavailable("The diagnostic report is too large; no report was saved.")
    try:
        clean = outbound_safety.sanitize_text(raw)
    except Exception as exc:
        raise _ReportUnavailable("Report redaction failed; no report was saved.") from exc
    if not clean.startswith("Nerva ") or clean == _WITHHELD:
        raise _ReportUnavailable("Report redaction failed; no report was saved.")
    if len(clean.encode("utf-8")) > MAX_REPORT_BYTES:
        raise _ReportUnavailable("The diagnostic report is too large; no report was saved.")
    return clean


def _is_win_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)


def _pin_windows_report_dir(directory: Path) -> int:
    import ctypes
    from ctypes import wintypes as w

    from .checkpoint_windows_fs import WindowsHistoryFs
    from .persistence.private_file import _verify_windows_acl, _windows_native

    api, advapi, kernel, _ = _windows_native()
    descriptor = ctypes.c_void_p()
    sid = api._current_sid()
    sddl = f"O:{sid}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{sid})"
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    handle = None
    try:
        # Open directory without FILE_SHARE_DELETE (0x3 = READ|WRITE) and with
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT so junctions/symlinks
        # never redirect and the directory cannot be swapped while writing.
        flags = 0x02000000 | 0x00200000
        raw_handle = kernel.CreateFileW(
            str(directory), 0x80 | 0x20000 | 0x40000 | 0x80000, 0x3, None, 3, flags, None
        )
        if raw_handle == ctypes.c_void_p(-1).value:
            raw_handle = kernel.CreateFileW(
                str(directory), 0x80 | 0x20000 | 0x40000, 0x3, None, 3, flags, None
            )
        if raw_handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        handle = raw_handle
        WindowsHistoryFs(api).verified_stamp(handle, directory=True)
        present, defaulted, dacl = w.BOOL(), w.BOOL(), ctypes.c_void_p()
        owner_ptr, owner_defaulted = ctypes.c_void_p(), w.BOOL()
        if advapi.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ) and present.value:
            has_owner = bool(
                advapi.GetSecurityDescriptorOwner(
                    descriptor, ctypes.byref(owner_ptr), ctypes.byref(owner_defaulted)
                )
                and owner_ptr.value
            )
            rc = (
                advapi.SetSecurityInfo(handle, 1, 0x1 | 0x4 | 0x80000000, owner_ptr, None, dacl, None)
                if has_owner
                else 1
            )
            if rc != 0:
                rc = advapi.SetSecurityInfo(handle, 1, 0x4 | 0x80000000, None, None, dacl, None)
            if rc != 0:
                raise ctypes.WinError(int(rc))
        _verify_windows_acl(api.acl_info(handle))
        pinned = handle
        handle = None
        return pinned
    finally:
        if handle is not None:
            kernel.CloseHandle(handle)
        kernel.LocalFree(descriptor)


def _create_windows_private_report(target: Path) -> int:
    from .persistence.private_file import _create_windows_private

    return _create_windows_private(target)


def _close_windows_report_handle(handle: int | None) -> None:
    from .persistence.private_file import _close_windows_handle

    _close_windows_handle(handle)


def _save_private_report_windows(text: str) -> Path:
    directory = data_path("support_reports")
    parent = directory.parent
    if _is_win_reparse(parent) or _is_win_reparse(directory):
        raise OSError("report directory is a symlink or reparse point")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _is_win_reparse(parent):
        raise OSError("report parent is a symlink or reparse point")
    directory.mkdir(mode=0o700, exist_ok=True)
    if _is_win_reparse(directory) or not directory.is_dir():
        raise OSError("report directory is a symlink or reparse point")

    dir_handle = _pin_windows_report_dir(directory)
    try:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        target = directory / f"nerva-debug-{stamp}-{secrets.token_hex(8)}.txt"
        if _is_win_reparse(target):
            raise OSError("report target is a reparse point")
        file_handle: int | None = _create_windows_private_report(target)
        data = text.encode("utf-8")
        try:
            try:
                with open(target, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                _close_windows_report_handle(file_handle)
                file_handle = None
        except BaseException:
            with suppress(OSError):
                target.unlink(missing_ok=True)
            raise
        return target
    finally:
        _close_windows_report_handle(dir_handle)


def _save_private_report(text: str) -> Path:
    """Create under the configured data root, pinning the final report directory."""
    if os.name == "nt":
        return _save_private_report_windows(text)
    directory = data_path("support_reports")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise OSError("report directory is a symlink")
    directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                           | getattr(os, "O_NOFOLLOW", 0))
    name = ""
    try:
        if not stat.S_ISDIR(os.fstat(directory_fd).st_mode):
            raise OSError("report directory is not a directory")
        if os.name != "nt":
            # Verified O_DIRECTORY fd: private directory, not a data file.
            os.fchmod(directory_fd, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        name = f"nerva-debug-{stamp}-{secrets.token_hex(8)}.txt"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        file_fd = os.open(name, flags, 0o600, dir_fd=directory_fd)
        try:
            if os.name != "nt":
                os.fchmod(file_fd, 0o600)
            data = text.encode("utf-8")
            offset = 0
            while offset < len(data):
                written = os.write(file_fd, data[offset:])
                if written <= 0:
                    raise OSError("report write stopped")
                offset += written
            os.fsync(file_fd)
        except BaseException:
            with suppress(OSError):
                os.unlink(name, dir_fd=directory_fd)
            raise
        finally:
            os.close(file_fd)
        return directory / name
    finally:
        os.close(directory_fd)


async def debug_command(ctx) -> str:
    """Save a bounded, local-only support report and give the owner its path."""
    if not ctx.principal.admin:
        return "Only the owner can create a diagnostic report; nothing was saved."
    if ctx.args.strip():
        return "Usage: /debug (no arguments); nothing was saved."
    if not SUPPORTED:
        return "Private local debug reports are unavailable on this platform; no report was saved."
    try:
        # This worker only reads. Cancellation before it returns cannot create a
        # report. The bounded, synchronous write below has no cancellation point.
        text = await asyncio.to_thread(_report_text, ctx.orch)
        path = _save_private_report(text)
    except _ReportUnavailable as exc:
        return str(exc)
    except OSError:
        logger.warning("Local diagnostic report could not be saved", exc_info=True)
        return "The local diagnostic report could not be saved. Check the hub log."
    except Exception:
        logger.warning("Local diagnostic report failed", exc_info=True)
        return "The local diagnostic report could not be prepared. Check the hub log."
    return f"Local diagnostic report: {path}"
