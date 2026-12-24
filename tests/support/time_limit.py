"""The per-test time limit also holds for what is left of a test that has failed.

pytest-timeout stops its clock at the first failure of a test, so that it never interrupts a
debugger. The teardown that follows then has no limit. One such teardown waited for ever (Python 3.12
does not come back from starting a process when every task of the loop is cancelled at once, gh-103847)
and held a CI job for 27 minutes, without a stack to show where. tests/conftest.py takes these
two hooks over; standard library and pytest only.
"""

from __future__ import annotations

import pytest

_LIMIT = pytest.StashKey()


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_set_timer(item, settings):
    item.stash[_LIMIT] = settings   # returns nothing, so pytest-timeout still sets its own timer


@pytest.hookimpl(trylast=True)      # after pytest-timeout has stopped its clock
def pytest_exception_interact(node):
    settings = node.stash.get(_LIMIT, None)
    if settings is not None and not node.config.getoption("usepdb", False):
        node.config.pluginmanager.hook.pytest_timeout_set_timer(item=node, settings=settings)
