"""Check actual access permissions of a newly written private file."""
import os
import stat
from pathlib import Path


def assert_private_file(path: str | Path) -> None:
    path = Path(path)
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        return

    import ctypes

    from agents.core.persistence.private_file import _windows_native

    info = os.lstat(path)
    assert (getattr(info, "st_file_attributes", 0) & 0x410) == 0, f"{path} is not a regular file"
    api, _, kernel, _ = _windows_native()
    handle = kernel.CreateFileW(str(path), 0x00020000, 0x7, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        owner, current, protected, aces = api.acl_info(handle)
    finally:
        kernel.CloseHandle(handle)
    # OWNER RIGHTS is scoped to the checked owner. SYSTEM and Administrators are trusted on Windows.
    owner_sids = {current, "S-1-3-4"}
    trusted = owner_sids | {"S-1-5-18", "S-1-5-32-544"}
    assert owner == current and protected
    assert any(sid in owner_sids and kind == "allow" for sid, kind in aces)
    assert all(sid in trusted and kind == "allow" for sid, kind in aces)


def let_other_accounts_write(path: str | Path) -> None:
    """Windows only: add an entry for Everyone, the counterpart of a group-writable mode.

    POSIX tests set the mode themselves; chmod changes no access list on Windows, so a test
    of "not private" needs this to mean anything there.
    """
    if os.name != "nt":
        return
    import shutil
    import subprocess

    done = subprocess.run([shutil.which("icacls") or "icacls", str(path), "/grant", "*S-1-1-0:(M)"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
