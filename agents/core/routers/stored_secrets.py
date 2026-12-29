"""Where the key to the stored secrets is, and the keys that ``.env`` still holds in plain text (H187).

Owner/admin only, reads included; a write also needs this origin. No answer has a key in it. The recovery key is
shown in the terminal alone (``nerva secrets keychain recovery-key``).

* ``GET  /api/admin/stored-secrets`` — the place of the key (``key_places.status``), and the names that could move.
* ``PUT  /api/admin/stored-secrets/key-place`` — ``{"place": "keychain", "keychain": NAME}``, or ``{"place": "file",
  "plain_text": true}``: the key back in a file, where it is stored in plain text.
* ``POST /api/admin/stored-secrets/move`` — ``{"name"}``: that key out of ``.env`` and into the encrypted store.
  ``still_in`` names the other lines of ``.env`` that hold the same key.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import owner_config
from agents.core.managed_scope import ManagedRefused
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .integrations_setup import WRITE_GUARDS, _QuietRoute
from .owner_config import _audit_log, _refused

router = APIRouter(tags=["integrations"], route_class=_QuietRoute)


class PlaceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    place: Literal["keychain", "file"]
    keychain: StrictStr = Field(default="", max_length=32)
    plain_text: StrictBool = False


class MoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=256)


def _state() -> dict:
    from agents.core.paths import data_root
    from agents.core.security import key_places, os_keychain

    state = key_places.status(Path(data_root()), ask=True)
    return {"key": {**state, "available": [{"name": name, "label": os_keychain.label(name), "missing": why}
                                           for name, why in state["available"].items()]},
            "in_plain_text": owner_config.in_plain_text(owner_config.live_environ())}


@router.get("/api/admin/stored-secrets", dependencies=[Depends(admin_guard)])
async def stored_secrets():
    return nocache_json(await asyncio.to_thread(_state))


@router.put("/api/admin/stored-secrets/key-place", dependencies=WRITE_GUARDS)
async def stored_secrets_key_place(body: PlaceBody):
    from agents.core import settings_audit
    from agents.core.paths import data_root
    from agents.core.secrets import SecretStoreError
    from agents.core.security import key_places
    from agents.core.security.os_keychain import KeychainError

    root = Path(data_root())
    if body.place == "file" and not body.plain_text:
        return nocache_json({"error": "plain_text", "detail": "in a file the key is stored in plain text: confirm that",
                             "needs": ["plain_text"]}, status_code=409)
    try:
        await asyncio.to_thread(key_places.to_keychain, root, body.keychain) if body.place == "keychain" else (
            await asyncio.to_thread(key_places.to_files, root))
    except ManagedRefused as exc:
        return await _refused(exc, "the key of the stored secrets")
    except (KeychainError, SecretStoreError, OSError) as exc:
        return nocache_json({"error": "keychain", "detail": f"not changed: {exc}"}, status_code=409)
    await asyncio.to_thread(settings_audit.record, _audit_log(), "secrets: the key of the stored secrets is "
                            + ("kept in the computer's keychain" if body.place == "keychain" else "stored in a file, in plain text")
                            + " (via hud)", "secret_key_moved")
    return nocache_json({"ok": True, **await asyncio.to_thread(_state)})


@router.post("/api/admin/stored-secrets/move", dependencies=WRITE_GUARDS)
async def stored_secrets_move(body: MoveBody):
    try:
        target = await asyncio.to_thread(owner_config.resolve, body.name)
        out = await asyncio.to_thread(lambda: owner_config.move_into_store(
            target, environ=owner_config.live_environ(), audit=_audit_log(), live=True, surface="hud"))
    except (owner_config.Refused, ManagedRefused) as exc:
        return await _refused(exc, body.name)
    return nocache_json({"ok": True, **out, **await asyncio.to_thread(_state)})
