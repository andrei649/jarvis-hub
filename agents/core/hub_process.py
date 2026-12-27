"""hub_process.py: the hub of one data root, seen from another process of this computer (H042).

``nerva status`` asks a hub over HTTP, so a hub that has not opened its port yet, or whose event
loop hangs, looks to it as if there were none. This module reads what a hub leaves beside its
data instead: the run record ``serve.py`` keeps from its first lines (``lifecycle_ledger``: the
process, its address, whether it served) and the kernel's lock on ``hub.lock``. Only then is the
hub itself asked, at the address its own record names, whether it is ready.

:func:`look` changes nothing. :func:`ask_to_stop` leaves a request the hub answers by draining and
ending with 0, on every system. :func:`signal_run` is for a run that does not answer: it signals
nothing unless the process is certainly still that run.
"""
from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from agents.core import install_identity
from agents.core import lifecycle_ledger as ledger

NOT_RUNNING, STARTING, READY = "not_running", "starting", "ready"
NOT_READY, STOPPING, NOT_ANSWERING = "not_ready", "stopping", "not_answering"
#: A process holds the data root and nothing says which (a hub in another container).
UNKNOWN = "unknown"
ASK_SECONDS = 3.0


@dataclass(frozen=True)
class Hub:
    """What :func:`look` found. ``detail`` is for a person; ``run`` is the record behind it."""

    state: str
    detail: str = ""
    pid: int | None = None
    host: str | None = None
    port: int | None = None
    manager: str = ""
    since: float | None = None
    run: dict | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.state != NOT_RUNNING

    @property
    def url(self) -> str | None:
        return None if self.port is None else f"http://{_dialled(self.host, brackets=True)}:{self.port}"

    def public(self) -> dict:
        shown = {key: value for key, value in asdict(self).items() if key != "run"}
        return {**shown, "url": self.url}


def _dialled(host: str | None, *, brackets: bool = False) -> str:
    """The address to dial for one a hub listens on: every address means this computer."""
    name = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host or "", host or "")  # nosec B104 - never bound
    return f"[{name}]" if brackets and ":" in name else name


def _ask(host: str | None, port: int) -> tuple[bool | None, str]:
    """``/readyz`` of the hub at that address: ``(ready, why not)``, or ``(None, …)`` when
    nothing answered. No proxy and no redirect: ``http.client`` does neither."""
    connection = HTTPConnection(_dialled(host), port, timeout=ASK_SECONDS)
    try:
        connection.request("GET", "/readyz", headers={"Cache-Control": "no-cache"})
        reply = connection.getresponse()
        body = json.loads(reply.read(64 * 1024))
    except (OSError, HTTPException):
        return None, f"nothing answered within {ASK_SECONDS:g} s at its address"
    except ValueError:
        return None, "something else answered at its address"
    finally:
        connection.close()
    if not isinstance(body, dict) or "ready" not in body:
        return None, "something else answered at its address"
    return bool(body["ready"]), "" if body["ready"] else str(body.get("reason") or "it is still loading")[:200]


def _locked_by(root: Path) -> int | None:
    try:
        with open(root / install_identity.HUB_LOCK_FILE, encoding="ascii") as handle:
            text = handle.read(32).strip()
    except (OSError, ValueError):
        return None
    return int(text) if text.isdigit() and int(text) > 0 else None


def runs(root: Path) -> list[dict]:
    return ledger.history(base=Path(root) / ledger.DIR_NAME)


def look(root: Path, *, now: Callable[[], float] = time.time,
         ask: Callable[[str | None, int], tuple[bool | None, str]] = _ask) -> Hub:
    """The hub of the data root *root*, as it is now. Read-only, and it creates nothing."""
    root, records = Path(root), runs(root)
    taken = install_identity.hub_lock_taken(root)
    pid = _locked_by(root) if taken else None
    if taken:
        run = next((one for one in records if one["pid"] == pid), None)
        if run is None or (run.get("ended") and ledger.is_running(run) is False):
            # A hub started another way (`python -m uvicorn agents.web:app`) keeps no record.
            return Hub(UNKNOWN, "a hub that keeps no run record, or one in another container, holds this data folder",
                       pid=pid)
    else:   # a start takes the lock once its modules are loaded, seconds after its record
        run = next((one for one in records if one.get("ended") is None), None)
        if run is None:
            last = records[0] if records else None
            return Hub(NOT_RUNNING, f"the last run {ledger.describe(last)}" if last else "it has not run here yet",
                       run=last)
    address = run.get("address") if isinstance(run.get("address"), dict) else {}
    port = address.get("port")
    known = {"pid": run["pid"], "host": address.get("host"), "manager": str(run.get("manager") or ""),
             "port": port if type(port) is int and 0 < port < 65536 else None,
             "since": run["started_at"], "run": run}
    if run.get("ended") or isinstance(run.get("stopping"), dict):
        return Hub(STOPPING, str((run.get("ended") or run["stopping"]).get("detail") or ""), **known)
    if not run.get("served_at"):
        age, held = now() - run["started_at"], run.get("held_s") or 0
        if age < held:
            return Hub(STARTING, f"it waits {held:g} s before it goes on: the runs before it ended abnormally", **known)
        slow = ". That is longer than a start takes: its log says what it waits for" if age - held > ledger.SLOW_START_S else ""
        return Hub(STARTING, f"started {int(max(0, age))} s ago{slow}", **known)
    if known["port"] is None:
        return Hub(UNKNOWN, "it serves, but its record does not say at which port", **known)
    ready, why = ask(known["host"], known["port"])
    return Hub(NOT_ANSWERING if ready is None else READY if ready else NOT_READY, why, **known)


def ask_to_stop(root: Path, hub: Hub) -> None:
    """Leave the request; the run answers it within a second once its event loop runs."""
    if hub.run is None:
        raise ValueError("there is no run to ask")
    ledger.ask_to_stop(Path(root) / ledger.DIR_NAME, hub.run)


def signal_run(hub: Hub, *, kill: bool = False) -> bool:
    """SIGTERM, or the end with no warning when *kill*. False, and nothing is sent, when it
    is not certain that the process is still this run. Windows has only the second."""
    if hub.run is None or ledger.is_running(hub.run) is not True or (os.name == "nt" and not kill):
        return False
    try:
        os.kill(hub.run["pid"], getattr(signal, "SIGKILL", signal.SIGTERM) if kill else signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True


__all__ = ["NOT_ANSWERING", "NOT_READY", "NOT_RUNNING", "READY", "STARTING", "STOPPING", "UNKNOWN", "Hub",
           "ask_to_stop", "look", "runs", "signal_run"]
