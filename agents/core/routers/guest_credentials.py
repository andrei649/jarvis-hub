"""H496 — the owner enters, or takes away, a key that one guest holds for itself.

Owner/admin only, from this origin. A key goes in once and never comes back out; who holds what
is in ``GET /api/security/posture`` (``credential_shares.guest_keys``).

* ``PUT    /api/security/guest-credentials`` — ``{"integration", "guest", "value"}``, with
  ``"acknowledge_training": true`` for a provider whose key needs that consent in Integrations too.
* ``DELETE /api/security/guest-credentials?integration=…&guest=…``

Each change is in the audit log before it is made, or it is not made. A rejected request is
answered without its input. Served from ``routers/security`` (which includes this router).
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr

from agents.core.app_state import get_orch
from agents.core.managed_scope import ManagedRefused
from agents.core.web_helpers import logger, nocache_json

from .integrations_setup import WRITE_GUARDS, _entry, _managed_refused, _QuietRoute

router = APIRouter(route_class=_QuietRoute, tags=["security"])

_STATUS = {"another_guest": 409, "hub_key": 409, "removed_key": 409, "too_many": 409, "store_unreadable": 503}


class GuestCredentialBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    integration: StrictStr = Field(min_length=3, max_length=160)
    guest: StrictStr = Field(min_length=3, max_length=200)
    value: SecretStr = Field(min_length=1, max_length=4096)
    #: For a provider that may train on what it is sent (Gemini): the owner knows it, as for its own key.
    acknowledge_training: StrictBool = False


async def _change(integration: str, make):
    from agents.core.security import credential_scope, guest_credentials

    audit = getattr(get_orch(), "audit", None)
    if audit is None:
        return nocache_json({"error": "audit_unavailable",
                             "detail": "the change cannot be written to the audit log; nothing was changed"},
                            status_code=503)
    try:
        kind, name = credential_scope.parse_integration(integration)
    except ValueError as exc:
        return nocache_json({"error": "invalid_guest_or_integration", "detail": str(exc)}, status_code=422)
    try:
        return nocache_json(await asyncio.to_thread(make, guest_credentials, kind, name, audit))
    except guest_credentials.GuestCredentialRefused as exc:
        return nocache_json({"error": exc.code, "detail": str(exc)}, status_code=_STATUS.get(exc.code, 422))
    except ManagedRefused as exc:                 # G1: the administrator decides which account is used
        return await _managed_refused(exc)
    except Exception as exc:  # noqa: BLE001 — the audit log or the store; never its words (a path, a value)
        logger.error("a guest's own key could not be changed (type=%s)", type(exc).__name__)
        return nocache_json({"error": "store_unavailable",
                             "detail": "the audit log or the hub's encrypted store could not be written; "
                                       "nothing was changed"}, status_code=503)


@router.put("/api/security/guest-credentials", dependencies=WRITE_GUARDS)
async def guest_credential_put(body: GuestCredentialBody):
    from agents.core import integrations_catalog

    entry = _entry(f"model.{body.integration.removeprefix('provider:')}")
    consent = integrations_catalog.key_consent(entry) if entry is not None else None
    if consent and not body.acknowledge_training:
        return nocache_json({"error": "selection_guard", "detail": consent["message"],
                             "needs": ["acknowledge_training"], "guards": [consent]}, status_code=409)
    return await _change(body.integration, lambda vault, kind, name, audit: vault.store_key(
        kind, name, body.guest, body.value.get_secret_value(), audit=audit))


@router.delete("/api/security/guest-credentials", dependencies=WRITE_GUARDS)
async def guest_credential_delete(integration: str = Query(min_length=3, max_length=160),
                                  guest: str = Query(min_length=3, max_length=200)):
    return await _change(integration, lambda vault, kind, name, audit: vault.remove_key(
        kind, name, guest, audit=audit))
