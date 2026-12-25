"""Local profile routing. A run ID distinguishes processes. It grants no access."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path

from agents.core.env_alias import preferred_name
from agents.core.paths import PROFILE_ENV, data_root, install_root, profile_name

FILE = "hub.endpoint.json"
HEADER = "X-Nerva-Profile-Run"
#: Beside the identity: the key this hub asks for, "owner", "user" (it has no owner key) or "none".
KEY_HEADER = "X-Nerva-Profile-Key"
_LOG = logging.getLogger(__name__)


def selections(environ: Mapping[str, str]) -> tuple[str, ...]:
    """Keep both spellings visible until the CLI can reject conflicting choices."""
    return tuple(environ[key] for key in (PROFILE_ENV, preferred_name(PROFILE_ENV))
                 if key and environ.get(key))


def _identity(root: Path, run: str) -> str:
    # A copied live directory must not route commands back to its original.
    # Keep the actual local path out of HTTP headers.
    location = os.path.normcase(str(root.resolve()))
    return hashlib.sha256(os.fsencode(location) + b"\0" + run.encode("ascii")).hexdigest()


def browser_host(root: Path, installation: str) -> str:
    # Browser storage follows the origin. Keep it separate even if two profiles swap ports.
    return f"nerva-{_identity(root, 'browser-' + installation)[:32]}.localhost"


@contextmanager
def publish(state, environ: Mapping[str, str], port: int, *, installation: str | None = None) -> Iterator[None]:
    """Publish only while this process holds the profile's hub lock.

    A crash or failed bind can leave a stale file. The client always checks
    the listening process before using it. Never infer ownership from this file.
    """
    from agents.core.persistence.json_store import atomic_write_json

    path = data_root(environ) / FILE
    run = uuid.uuid4().hex
    name = profile_name(environ)
    state.profile_run = _identity(path.parent, run) if name else "default"
    state.profile_host = browser_host(path.parent, installation) if installation else None
    # Discovery must describe the running hub even if process settings change later.
    selection = {"JARVIS_HOME": str(install_root(environ).absolute()), PROFILE_ENV: name or "default"}
    state.profile_inventory = (selection, installation) if installation else None
    written = False
    try:
        try:
            atomic_write_json(path, {"port": port, "run": run})
            written = True
        except OSError:
            _LOG.warning("Could not publish the profile port. Local discovery is unavailable.")
        yield
    finally:
        state.profile_run = None
        state.profile_host = None
        state.profile_inventory = None
        try:
            if written:
                path.unlink(missing_ok=True)
        except OSError:
            _LOG.warning("Could not clear the local profile port record.")


@contextmanager
def connected(port: int, seconds: float, *, connect: float) -> Iterator[HTTPConnection]:
    """A direct connection to a local hub, cut after *seconds* whatever the other side does.

    A socket timeout applies to each receive, so a listener that sends one byte at a time
    never meets it. No proxy and no redirect: ``http.client`` does neither.
    """
    connection = HTTPConnection("127.0.0.1", port, timeout=min(seconds, connect))
    timer, started = None, time.monotonic()
    try:
        connection.connect()
        line = connection.sock          # http.client forgets it while the answer is still being read

        def cut() -> None:
            try:
                line.shutdown(socket.SHUT_RDWR)
            except OSError:             # already closed
                return

        timer = threading.Timer(max(0.0, started + seconds - time.monotonic()), cut)
        timer.daemon = True
        timer.start()
        yield connection
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def read(environ: Mapping[str, str]) -> tuple[int, str]:
    """A local record can supply only a port and a run ID, never a host or credentials."""
    path = data_root(environ) / FILE
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing profile endpoint")
    with path.open("rb") as source:
        raw = source.read(257)
    if len(raw) > 256:
        raise ValueError("invalid profile endpoint")
    value = json.loads(raw)
    if isinstance(value, dict):
        port, run = value.get("port"), value.get("run")
        if (type(port) is int and 1 <= port <= 65535
                and isinstance(run, str) and re.fullmatch("[0-9a-f]{32}", run)):
            return port, _identity(path.parent, run)
    raise ValueError("invalid profile endpoint")
