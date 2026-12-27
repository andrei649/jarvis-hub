"""hub_restart.py — the hub asking itself to restart (H010).

An in-place restore cannot overwrite the state DBs while the hub's stores hold them
open, so an approved restore is *staged* and the hub restarts to apply it before any
store opens (``serve.apply_staged_restore``). This module is the seam between the
code that wants the restart and the process that can do it:

* ``serve.py`` installs a stopper for the uvicorn server it runs (``install``) and,
  once the server has drained and returned, starts again when a restart was requested
  (``serve.run_server``): a same-pid re-exec on POSIX; on Windows an exit with
  ``serve.RESTART_EXIT_CODE`` under the NSSM service (NSSM relaunches it), or a
  successor process the standalone app spawns before it exits.
* Anything else asks with ``request(reason)``. Without an installed stopper — the hub
  started some other way (``python -m uvicorn agents.web:app``, a test client) — the
  answer is ``False`` and the caller tells the owner to restart the hub themselves;
  nothing pretends a restart is coming.
* An uninstall approved in the app stops the hub for good: ``request_exit(last_act)`` (H174).
  ``serve.run_server`` runs *last_act* once the server has drained, and leaves with its status.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

logger = logging.getLogger("jarvis.hub_restart")

_lock = threading.Lock()
_stopper: Callable[[], None] | None = None
_requested: str | None = None
_last_act: Callable[[], int] | None = None


def install(stopper: Callable[[], None]) -> None:
    """Register the callable that makes the running server stop (serve.py only)."""
    global _stopper
    with _lock:
        _stopper = stopper


def available() -> bool:
    """Whether this process can restart itself (a stopper is installed)."""
    with _lock:
        return _stopper is not None


def request(reason: str) -> bool:
    """Ask the running hub to stop and start again; False when nothing can restart it."""
    global _requested
    with _lock:
        stopper = _stopper
        if stopper is None:
            return False
        _requested = str(reason or "restart")
    logger.warning("hub restart requested: %s", _requested)
    stopper()
    return True


def request_exit(reason: str, last_act: Callable[[], int]) -> bool:
    """Ask the running hub to stop and not start again; False when nothing can stop it."""
    global _last_act
    with _lock:
        stopper = _stopper
        if stopper is None:
            return False
        _last_act = last_act
    logger.warning("hub exit requested: %s", reason)
    stopper()
    return True


def last_act() -> Callable[[], int] | None:
    """What this process does once its server has drained, when it was asked to stop for good."""
    return _last_act


def requested() -> str | None:
    """The reason a restart was requested in this process, or None."""
    return _requested


def reset() -> None:
    """Forget the stopper and any request (tests, and serve.py before it re-execs)."""
    global _stopper, _requested, _last_act
    with _lock:
        _stopper = None
        _requested = None
        _last_act = None


__all__ = ["available", "install", "last_act", "request", "request_exit", "requested", "reset"]
