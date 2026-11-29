"""Marks for tests of features the product itself declares unsupported on a platform.

A mark here is never a way to get a green run. Each one is tied to the product's
own support flag, so the tests run again the day the product supports the
platform, and each names its class in docs/finish/windows-lane.md, where the
reason is written out.
"""
import pytest

from agents.core.file_checkpoint_history import HISTORY_SUPPORTED

#: File checkpoint history locks through O_DIRECTORY directory descriptors. Where
#: the platform has none (Windows) the product refuses with
#: ``history_unsupported_platform`` / ``unsupported_platform`` by design; that
#: refusal is covered on every platform by tests that force the flag off.
checkpoint_history_posix = pytest.mark.skipif(
    not HISTORY_SUPPORTED,
    reason="windows-lane checkpoint-posix: file checkpoint history needs O_DIRECTORY (POSIX only)",
)
