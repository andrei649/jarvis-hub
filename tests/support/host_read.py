"""``host_identity.identity()`` reads the host once and keeps the answer for the life of the process.

A test that says what its host is with ``JARVIS_CONTAINER`` is therefore right only when nothing read
the host before it, and what it says stays for the tests after it. :func:`bare_host` has neither
problem. A module that imports :func:`host_was_read_in_a_container` runs in the unlucky order each time.
"""

from __future__ import annotations

import functools

import pytest

from agents.core import host_identity


@pytest.fixture(scope="module", autouse=True)
def host_was_read_in_a_container():
    """An earlier test of this process has read the host, and it was a container."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("JARVIS_CONTAINER", "docker")
        host_identity.identity.cache_clear()
        assert host_identity.identity().container == "docker"
    yield
    try:
        assert host_identity.identity().container == "docker", "what a test said about its host stayed after it"
    finally:
        host_identity.identity.cache_clear()


def bare_host(monkeypatch) -> None:
    """For this test alone, the host is no container, whatever read it before."""
    monkeypatch.setenv("JARVIS_CONTAINER", "none")
    monkeypatch.setattr(host_identity, "identity",
                        functools.lru_cache(maxsize=1)(host_identity.identity.__wrapped__))
