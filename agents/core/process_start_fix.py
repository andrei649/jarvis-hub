"""A process start that is cancelled together with every other task still ends.

``asyncio.create_subprocess_exec`` of Python 3.12 can wait for ever. Its caller and the loop's own task that
connects the pipes are cancelled together when ``asyncio.run`` ends. The caller then waits for the killed process,
and the loop reports that end only once every pipe has been connected, which now never happens (CPython
gh-103847, corrected in 3.13 and later only). A hub told to stop at the moment it started a sandboxed script, an MCP
server or a voice engine hung there until its service manager killed it, and the next start took that for a crash.

:func:`apply` gives the running Python the same rule: when the process has ended and a pipe was never
connected, whoever waits for the end is told. It changes nothing else, and does nothing on a Python that has it.
"""
from __future__ import annotations

import functools
import sys
from asyncio.base_subprocess import BaseSubprocessTransport

_CORRECTED_IN = (3, 13)


def apply() -> bool:
    """Correct the running Python once. True when the correction is in force here because of this module."""
    original = BaseSubprocessTransport._try_finish
    if getattr(original, "_nerva_corrected", False):
        return True
    if sys.version_info >= _CORRECTED_IN:
        return False

    @functools.wraps(original)
    def _try_finish(self):
        original(self)
        if self._returncode is None or self._finished or all(pipe is not None for pipe in self._pipes.values()):
            return
        for waiter in self._exit_waiters or ():
            if not waiter.done():
                waiter.set_result(self._returncode)

    _try_finish._nerva_corrected = True
    BaseSubprocessTransport._try_finish = _try_finish
    return True
