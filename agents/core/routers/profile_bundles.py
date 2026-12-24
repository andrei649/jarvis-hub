"""Which profile a settings edit applies to, and profiles as files (H203, H641).

``GET /api/profile-scope`` is what the HUD shows before an edit. The bundle routes
export the running profile and turn a bundle into a new one; they write beside this hub's
data, so they answer only its owner on this computer. The import is preview first: it
takes the digest the preview returned and refuses any other file.
"""
from __future__ import annotations

import asyncio
import base64
import os
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from agents.core.app_state import get_orch
from agents.core.profile_bundle import MAX_BUNDLE_BYTES, BundleError, digest_mark
from agents.core.routers._deps import _web, admin_guard, direct_local_owner, user_guard
from agents.core.security.types import SecurityEvent, SecurityEventType
from agents.core.web_helpers import nocache_json, read_bounded_body

router = APIRouter()


def _environment(request: Request) -> dict[str, str]:
    """This hub's own selection, as it was when the hub started."""
    selection = getattr(request.app.state, "profile_inventory", None)
    return {**os.environ, **(selection[0] if selection else {})}


@router.get("/api/profile-scope", dependencies=[Depends(user_guard)])
def profile_scope_view(request: Request):
    """The profile this hub edits and whether there are ``others``; null when they could not be
    listed: a page then shows the scope instead of assuming one profile. Whoever may write here
    may read this. The names of the other profiles are the owner's."""
    from agents.core.local_profiles import list_profiles

    profile, scope = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        names = [row["name"] for row in list_profiles(_environment(request))["profiles"]]
    except (OSError, RuntimeError, ValueError):
        names = None
    view = {"profile": profile, "scope": scope, "others": None if names is None else len(names) > 1}
    if _web()._web_principal(request).admin:
        view["profiles"] = names
    return nocache_json(view)


def _local_owner(request: Request) -> None:
    if not direct_local_owner(request):
        raise HTTPException(403, "direct local owner required")


def _refused(exc: BundleError) -> JSONResponse:
    return nocache_json({"error": exc.code, "detail": exc.detail, "problems": list(exc.problems)}, exc.status)


async def _bundle(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip":
        raise BundleError("not_a_bundle", "send the bundle as application/zip", status=415)
    data = await read_bounded_body(request, MAX_BUNDLE_BYTES)
    if data is None:
        raise BundleError("too_large", "the file is too large for a profile bundle", status=413)
    return data


async def _audit(preview: str, action: str) -> None:
    log = getattr(get_orch(), "audit", None)
    if log is not None:
        await asyncio.to_thread(log.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
            content_preview=preview, action_taken=action))


@router.get("/api/admin/profile-bundle", dependencies=[Depends(admin_guard), Depends(_local_owner)])
async def export_bundle(request: Request):
    """The running profile as a bundle (base64), what it holds and what stayed here."""
    from agents.core.profile_bundle_export import export_profile

    try:
        done: dict[str, Any] = await asyncio.to_thread(export_profile, _environment(request))
    except BundleError as exc:
        return _refused(exc)
    await _audit(f"profile {done['name']} exported ({digest_mark(done['digest'])})", "profile_export")
    return nocache_json({**done, "data": base64.b64encode(done["data"]).decode("ascii")})


@router.post("/api/admin/profile-bundle/preview", dependencies=[Depends(admin_guard), Depends(_local_owner)])
async def preview_bundle(request: Request, name: str | None = Query(None, max_length=64)):
    """What importing the bundle in the body would make. Writes nothing."""
    from agents.core.profile_bundle_import import preview

    try:
        return nocache_json(await asyncio.to_thread(preview, _environment(request), await _bundle(request), name))
    except BundleError as exc:
        return _refused(exc)


@router.post("/api/admin/profile-bundle/import", dependencies=[Depends(admin_guard), Depends(_local_owner)])
async def import_bundle(request: Request, name: str = Query(..., max_length=64),
                        digest: str = Query(..., max_length=80)):
    """Make the new profile *name* from the bundle in the body, if it is the previewed one."""
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.profile_bundle_import import apply, kernel_authorizer

    orch = get_orch()
    try:
        done = await asyncio.to_thread(
            apply, _environment(request), await _bundle(request), name=name, digest=digest,
            authorize=kernel_authorizer(make_action_kernel(orch) if orch else None))
    except BundleError as exc:
        return _refused(exc)
    await _audit(f"profile {done['name']} imported ({digest_mark(done['digest'])})", "profile_import")
    return nocache_json(done)
