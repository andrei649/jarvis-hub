"""Host capability probe route (op-host-probe) — ``GET /api/host/probe``.

One user-guarded, read-only route that runs :func:`agents.core.host_probe.probe_host`
off the event loop and returns its facts verbatim: platform, optional-dependency
presence, tri-state permissions, the closed refusal vocabulary this host trips,
and the owner flags it only *reports* — plus ``identity`` (H283,
:mod:`agents.core.host_identity`): what kind of machine this is, in closed words,
with the machine id only as a keyed hash prefix.  It never actuates, never prompts for an
OS permission, and never mounts a driver — the honesty surface for the desktop
operator, nothing more.

``setup`` in the same answer is the ordered path to a working desktop operator
(:mod:`agents.core.desktop_setup`), and ``POST /api/host/desktop-access`` (admin) is
the proof at its end (H044): one look and one picture through the driver, asked of the
Action Kernel like any other step and thrown away. It says what *this hub* may do,
which on a Mac is not what a terminal may do.

A probe failure is itself reported honestly (``probed: false``,
``reason: probe_failed``) with no exception text, so the HUD can say "not
probed" instead of painting an empty, green-chipped host.
"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends

from agents.core import desktop_access, desktop_setup, host_identity
from agents.core.app_state import get_orch
from agents.core.host_probe import REFUSAL_HINTS, REFUSAL_REASONS, probe_host
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["host"])

# Monkeypatch seam for tests (the route never imports OS libraries itself).
_probe = probe_host


def _identity():
    """What kind of machine this is (H283): container, WSL, Termux, supervisor, terminal,
    a hashed machine id — the same facts the model is told, detected once per process."""
    return host_identity.identity()


@router.get("/api/host/probe", dependencies=[Depends(user_guard)])
async def host_probe():
    """What this host can honestly offer the computer operator, and why not."""
    vocabulary = sorted(REFUSAL_REASONS)
    try:
        probe = await asyncio.to_thread(_probe)
    except Exception:
        # Never carry host exception text upward; say only that the probe did not run.
        return nocache_json({
            "ok": False,
            "probed": False,
            "reason": "probe_failed",
            "vocabulary": vocabulary,
            "probed_at": time.time(),
        })
    payload = probe.to_dict()
    try:
        identity = await asyncio.to_thread(lambda: _identity().to_dict())
    except Exception:
        # Separate from the probe: a detector bug never turns a good probe into a failure.
        identity = {"detected": False, "reason": "identity_failed"}
    payload.update({
        "identity": identity,
        "setup": desktop_setup.plan(probe).to_dict(),
        "probed": True,
        "vocabulary": vocabulary,
        "vocabulary_hints": dict(REFUSAL_HINTS),
        "probed_at": time.time(),
    })
    return nocache_json(payload)


#: Longer than any honest look takes. One program that hangs can hold up the whole list.
LOOK_SECONDS = 30.0


class _OffLoop:
    """The driver on a thread of its own: reading the tree of a slow program must not stop the hub."""

    requires_kernel = True

    def __init__(self, driver) -> None:
        self.driver = driver

    async def perform(self, action: str, args: dict):
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(lambda: asyncio.run(self.driver.perform(action, args))), LOOK_SECONDS)
        except TimeoutError:
            return {"ok": False, "reason": "no_answer_in_time"}


@router.post("/api/host/desktop-access", dependencies=[Depends(admin_guard)])
async def desktop_access_check():
    """May this hub really see the screen: one look, one picture, nothing kept (H044)."""
    from agents.core.desktop_operator import DesktopActionExecutor
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.routers import multimodal

    try:
        probe = await asyncio.to_thread(_probe)
    except Exception:
        return nocache_json({"effective": False, "reason": "probe_failed", "checks": []})
    choice = await asyncio.to_thread(multimodal.driver_for_host, probe) if multimodal.desktop_host_enabled() else None
    executor = None
    if choice is not None and choice.ok:
        executor = DesktopActionExecutor(_OffLoop(choice.driver), authorizer=make_action_kernel(get_orch()))

    async def look(action: str):
        if executor is None:
            return {"ok": False, "reason": choice.reason if choice is not None else "desktop_host_disabled"}
        outcome = await executor.perform({"action": action, "args": {}})
        if outcome.status == "completed":
            return outcome.output
        if outcome.status == "queued":
            return {"ok": False, "reason": "held_for_approval"}
        return {"ok": False, "reason": outcome.reason or "kernel_refused",
                "hint": "Nerva's own rules held this back; it did not get as far as the screen."}

    try:
        return nocache_json(await desktop_access.check_access(look, probe))
    finally:
        close = getattr(choice.driver, "close", None) if choice is not None else None
        if callable(close):
            await close()
