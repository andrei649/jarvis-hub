"""Marks for tests of features the product itself declares unsupported on a platform.

A mark here is never a way to get a green run. Each one is tied to the product's
own support flag, so the tests run again the day the product supports the
platform, and each names its class in docs/finish/windows-lane.md, where the
reason is written out.
"""
import pytest

from agents.core.autonomy.jobs_scripts import SCRIPTS_SUPPORTED
from agents.core.file_browser import SUPPORTED as FILE_BROWSER_SUPPORTED
from agents.core.file_checkpoint_history import HISTORY_SUPPORTED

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
