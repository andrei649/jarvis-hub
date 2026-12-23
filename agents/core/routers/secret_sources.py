"""Where each provider and bot key comes from, for the owner's screen (H494).

Owner/admin only, reads included: the list says which keys exist and where. It carries
names, places and states; never a value, a reference, an address or a token. The
sources themselves are set up on the hub's own machine (``nerva secrets``,
docs/SECRET_SOURCES.md): nothing here can add a reference, a program or an adapter.

* ``GET  /api/admin/secret-sources`` — one row per key that has a home: the place that
  answers for it, whether it has a usable value now, the other places that also hold it
  (``still_read``: those something else still reads), and the parts of the running hub that
  have not taken its last change yet (``waiting``).
* ``POST /api/admin/secret-sources/refresh`` — ask every source now and apply what changed.
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, Depends

from agents.core.app_state import get_orch
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .integrations_setup import WRITE_GUARDS

router = APIRouter(tags=["integrations"])


async def _listing() -> dict:
    from agents.core.security.secret_sources import hub, leases

    try:
        rows, waiting = await asyncio.to_thread(leases.LEASES.describe), hub.UNAPPLIED.waiting()
        return {"keys": [{**row, "waiting": waiting.get(row["name"], [])} for row in rows], "readable": True}
    except Exception:  # noqa: BLE001 - the encrypted store cannot be opened; the keys are refused
        return {"keys": [], "readable": False}


@router.get("/api/admin/secret-sources", dependencies=[Depends(admin_guard)])
async def secret_sources_list():
    return nocache_json(await _listing())


@router.post("/api/admin/secret-sources/refresh", dependencies=WRITE_GUARDS)
async def secret_sources_refresh():
    from agents.core.security.secret_sources import hub, leases

    if not leases.running():
        return nocache_json({"error": "not_running"}, status_code=409)
    changed = await hub.ask_again(get_orch())
    with contextlib.suppress(Exception):     # an unreadable store: the listing below says so
        await asyncio.to_thread(leases.LEASES.check_handles)
    return nocache_json({"ok": True, "changed": sorted(changed), **await _listing()})
