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

#: File checkpoint history runs on POSIX (O_DIRECTORY descriptors) and Windows 11 NTFS
#: (reparse-safe Win32 handles, #1496). Only where ``HISTORY_SUPPORTED`` is false does
#: the product refuse with ``history_unsupported_platform`` / ``unsupported_platform``;
#: that refusal is covered on every platform by tests that force the flag off.
checkpoint_history_posix = pytest.mark.skipif(
    not HISTORY_SUPPORTED,
    reason="windows-lane checkpoint-posix: file checkpoint history needs O_DIRECTORY (POSIX only)",
)

#: Scheduled Python scripts run on POSIX (no-follow directory descriptors) and Windows 11
#: NTFS (reparse-safe handle verification + Job Object containment, #1492). Only where
#: ``SCRIPTS_SUPPORTED`` is false does the product refuse; refusal tests are unmarked.
scheduled_scripts_posix = pytest.mark.skipif(
    not SCRIPTS_SUPPORTED,
    reason="windows-lane scheduled-scripts-posix: scheduled Python scripts need a POSIX local target",
)

#: The file browser runs on POSIX (``openat`` + ``O_NOFOLLOW``) and Windows 11 NTFS
#: (``FILE_FLAG_OPEN_REPARSE_POINT`` + final-path containment, #1493). Only where
#: ``FILE_BROWSER_SUPPORTED`` is false does it approve no folder; refusal tests run everywhere.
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

# A person's terminal is a pseudo-terminal the test holds the other end of (pty, POSIX only).
pseudo_terminal_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane os-posix-api: the test types into a pseudo-terminal, which needs os.openpty",
)

#: The SSH gateway tests put a stand-in ``ssh`` on the path as an executable ``#!`` script,
#: which Windows cannot start by that name.
ssh_forward_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane os-posix-api: the stand-in ssh is a #! script",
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

#: H271/H494 — the stand-in password managers are scripts with an interpreter line. Windows
#: starts only an .exe here (a .cmd or .bat would go through its command shell, and is refused).
helper_program_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane helper-program-posix: the stand-in password manager is an executable script (POSIX only)",
)

#: H043 — the stand-in for the installed desktop app is a script with an interpreter line, too.
desktop_app_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane helper-program-posix: the stand-in desktop app is an executable script (POSIX only)",
)

#: H219/H280 — so is the stand-in for ``docker``, whose containers are process groups.
fake_docker_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane helper-program-posix: the stand-in docker is an executable script (POSIX only)",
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


def linked_test_file(link: Path, target: Path) -> Path:
    """Keep a readable file behind the link even without Windows symlink privileges."""
    try:
        link.symlink_to(target)
        return link
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        import _winapi

        folder = link.parent / (link.name + ".source")
        folder.mkdir()
        (folder / target.name).write_bytes(target.read_bytes())
        _winapi.CreateJunction(str(folder), str(link))
        return link / target.name


def unlink_reparse_link(link: Path) -> None:
    """Remove a symlink or NTFS directory junction created by ``make_reparse_link``."""
    if os.name == "nt" and not link.is_symlink():
        os.rmdir(link)
    else:
        link.unlink()

#: A mount that owns its files is told apart by the file's user, which only POSIX has.
posix_file_owner = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane os-posix-api: a file's owning user and chmod are POSIX; Windows has its own replace",
)

#: ``agents/cli/acp_hub.py`` takes SIGTERM as the end of the editor's pipe. Windows ends a program
#: without telling it; there the hub lets the conversation go when its lease runs out.
editor_signal_posix = pytest.mark.skipif(
    os.name == "nt",
    reason="windows-lane os-posix-api: an editor ends its agent with SIGTERM on POSIX only",
)
