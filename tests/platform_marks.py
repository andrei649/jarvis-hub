"""Marks for tests of features the product itself declares unsupported on a platform.

A mark here is never a way to get a green run. Each one is tied to the product's
own support flag, so the tests run again the day the product supports the
platform, and each names its class in docs/finish/windows-lane.md, where the
reason is written out.
"""
import os
from pathlib import Path

import pytest

from agents.core.autonomy.jobs_scripts import SCRIPTS_SUPPORTED
from agents.core.detached_kernel import MAILBOX_HOST_POSIX
from agents.core.file_browser import SUPPORTED as FILE_BROWSER_SUPPORTED
from agents.core.file_checkpoint_history import HISTORY_SUPPORTED
from agents.core.image_generation_runtime import DIR_FSYNC_SUPPORTED
from agents.core.session_kernels import OWNER_LOCK_SUPPORTED
from scripts.venv_ownership import OWNERSHIP_SUPPORTED as VENV_OWNERSHIP_SUPPORTED

#: File checkpoint history locks through O_DIRECTORY directory descriptors. Where
#: the platform has none (Windows) the product refuses with
#: ``history_unsupported_platform`` / ``unsupported_platform`` by design; that
#: refusal is covered on every platform by tests that force the flag off.
checkpoint_history_posix = pytest.mark.skipif(
    not HISTORY_SUPPORTED,
    reason="windows-lane checkpoint-posix: file checkpoint history needs O_DIRECTORY (POSIX only)",
)

#: Scheduled Python scripts are read through no-follow directory descriptors and run on
#: the POSIX terminal rail; elsewhere the product refuses with "currently require a POSIX
#: local target". Tests that prove the refusal are not marked.
scheduled_scripts_posix = pytest.mark.skipif(
    not SCRIPTS_SUPPORTED,
    reason="windows-lane scheduled-scripts-posix: scheduled Python scripts need a POSIX local target",
)

#: The file browser walks an approved folder with ``openat`` and ``O_NOFOLLOW``. Where the
#: platform has neither (Windows) it approves no folder and every route answers as if
#: nothing were configured. A test that forces the flag off proves that on every platform.
file_browser_posix = pytest.mark.skipif(
    not FILE_BROWSER_SUPPORTED,
    reason="windows-lane file-browser-roots: the file browser needs openat and O_NOFOLLOW (POSIX only)",
)

#: POSIX FIFO special files (``os.mkfifo`` / ``S_IFIFO``) do not exist as filesystem
#: inodes on Windows; tests that specifically construct a FIFO inode run where supported.
posix_fifo = pytest.mark.skipif(
    not hasattr(os, "mkfifo"),
    reason="windows-lane os-posix-api: POSIX FIFO special files require os.mkfifo",
)

#: ``scripts/venv_ownership.py`` inspects POSIX UIDs and explicitly returns
#: ``ownership_unchecked_windows`` on Windows.
venv_ownership_posix = pytest.mark.skipif(
    not VENV_OWNERSHIP_SUPPORTED,
    reason="windows-lane install-ownership: venv UID ownership inspection is POSIX only",
)

#: ``agents/core/detached_kernel.py::MAILBOX_IO`` runs inside the Linux Docker container
#: tmpfs over ``O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK`` directory descriptors; host-interpreter
#: mailbox tests run where those container descriptors exist.
detached_mailbox_posix = pytest.mark.skipif(
    not MAILBOX_HOST_POSIX,
    reason="windows-lane detached-kernel-posix: container tmpfs mailbox uses O_DIRECTORY/O_NONBLOCK dir_fd",
)

#: ``agents/core/image_generation_runtime.py`` and ``activation_hints.py`` fsync parent
#: directory descriptors only where ``DIR_FSYNC_SUPPORTED`` is True (POSIX).
dir_fsync_posix = pytest.mark.skipif(
    not DIR_FSYNC_SUPPORTED,
    reason="windows-lane dir-fsync-posix: directory descriptor os.fsync requires POSIX",
)

#: ``agents/core/session_kernels.py`` holds ``<owner>/.lock`` with ``fcntl.flock`` where
#: ``OWNER_LOCK_SUPPORTED`` is True; elsewhere owner directories age out.
kernel_owner_lock_posix = pytest.mark.skipif(
    not OWNER_LOCK_SUPPORTED,
    reason="windows-lane kernel-owner-lock-posix: kernel owner .lock sweep uses fcntl.flock",
)


def make_reparse_link(
    link: Path,
    target: Path,
    *,
    target_is_directory: bool = False,
    scratch_root: Path | None = None,
) -> None:
    """Create a symlink, or an NTFS junction when non-admin Windows lacks WinError 1314 privilege."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        import _winapi

        if target_is_directory or target.is_dir():
            junction_target = target
        else:
            base = scratch_root if scratch_root is not None else target.parent
            junction_target = base / ".ntfs-junction-target"
            junction_target.mkdir(exist_ok=True)
        _winapi.CreateJunction(str(junction_target), str(link))


def unlink_reparse_link(link: Path) -> None:
    """Remove a symlink or NTFS directory junction created by ``make_reparse_link``."""
    if os.name == "nt" and not link.is_symlink():
        os.rmdir(link)
    else:
        link.unlink()
