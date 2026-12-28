"""H211 - UI plugins: review one from a repository or a folder, ask for the install, open it, end it.

``GET /api/ui-plugins``                 what is installed, what waits for a decision, the local folders;
``POST /api/ui-plugins/review``         read a plugin and answer with every file of it (nothing runs);
``GET /api/ui-plugins/package/{sha256}``  the files of a package that was reviewed, waits or is installed;
``POST /api/ui-plugins/install``        queue the ``ui_plugins.install`` card for a reviewed package;
``PATCH /api/ui-plugins/{id}``          turn it, or one of its permissions, on or off;
``DELETE /api/ui-plugins/{id}``         remove it with its files;
``POST /api/ui-plugins/{id}/open``      a ticket for its frame;
``GET /api/ui-plugins/{id}/read/{fact}``  one fact for the open frame, if the owner allowed it;
``GET /ui-plugins/frame/{ticket}/{what}``  the documents and files of an open frame.

All are the owner's, except the last: a frame of nobody's origin sends no sign-in, so the ticket in
its address is the credential (:mod:`agents.core.ui_plugins.frame`). The page of the hub that shows
the frame passes messages on; the frame itself reaches none of these routes.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from agents.core.app_state import get_orch
from agents.core.ui_plugins import frame, sources, store
from agents.core.ui_plugins.package import PluginRefused
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard, audit_door
from .skill_setup import WRITE_GUARDS, _QuietRoute, _unavailable

router = APIRouter(route_class=_QuietRoute, tags=["ui-plugins"])

ID = r"^[a-z][a-z0-9-]{1,39}$"
_STATUS = {
    "not_found": 404, "not_installed": 404, "not_in_repository": 404, "not_in_folder": 404, "already_installed": 409,
    "too_many_plugins": 409, "not_approved": 409, "turned_off": 409, "package_changed": 409, "address_not_usable": 409,
    "emergency_stop": 423, "safe_mode": 423, "not_granted": 403, "egress_denied": 403, "too_large": 413, "fetch_failed": 502,
    "store_unavailable": 503, "approval_queue_unavailable": 503, "approval_queue_refused": 503, "unknown_kind": 503,
}


def _refusal(exc: PluginRefused):
    return nocache_json({"error": exc.code, **({"detail": exc.detail} if exc.detail else {})}, status_code=_STATUS.get(exc.code, 422))


class ReviewBody(BaseModel):
    """A repository on GitHub (with a commit, branch or tag, and a folder in it), or a local folder."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: StrictStr = Field(default="", max_length=400)
    ref: StrictStr = Field(default="", max_length=200)
    path: StrictStr = Field(default="", max_length=256)
    folder: StrictStr = Field(default="", max_length=64)

    @model_validator(mode="after")
    def _one_place(self):
        if bool(self.repo) == bool(self.folder) or (self.folder and (self.ref or self.path)):
            raise ValueError("name a repository or a local folder")
        return self


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    package_sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class SwitchBody(BaseModel):
    """``enabled`` for the plugin, or ``permission`` with ``on``."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: StrictBool | None = None
    permission: StrictStr = Field(default="", max_length=64)
    on: StrictBool | None = None

    @model_validator(mode="after")
    def _one_switch(self):
        if (self.enabled is None) == (not self.permission) or bool(self.permission) != (self.on is not None):
            raise ValueError("turn the plugin or one permission on or off")
        return self


class OpenBody(BaseModel):
    """``base`` is the address the page is on: the frame's policy names it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    base: StrictStr = Field(min_length=8, max_length=600)


@router.get("/api/ui-plugins", dependencies=[Depends(admin_guard)])
async def ui_plugins_list():
    try:
        listed = await asyncio.to_thread(store.listing, get_orch())
    except PluginRefused as exc:
        return _refusal(exc)
    return nocache_json({**listed, "halted": await asyncio.to_thread(frame.halted) or None,
                         "folders": await asyncio.to_thread(sources.folders), "folders_path": str(sources.folders_root())})


@router.post("/api/ui-plugins/review", dependencies=WRITE_GUARDS)
async def ui_plugins_review(body: ReviewBody):
    """Read a plugin and answer with all its files. A repository is read at one commit, through the
    kernel's egress gate, on GitHub's hosts only. Nothing is installed and nothing runs."""
    from .skill_taps import _egress_gate, _open_fetcher

    orch = get_orch()
    if not orch:
        return _unavailable()
    try:
        if body.folder:
            package, source = await asyncio.to_thread(sources.from_folder, body.folder)
        else:
            grants = [0]
            async with _open_fetcher(orch, _egress_gate(orch, grants, "UI plugin review")) as fetch:
                package, source = await sources.from_github(fetch, body.repo, body.ref, body.path)
            if grants[0] < 1:
                return nocache_json({"error": "authorization_unavailable"}, status_code=503)
        return nocache_json(await asyncio.to_thread(store.stage, package, source))
    except PluginRefused as exc:
        return _refusal(exc)


@router.get("/api/ui-plugins/package/{digest}", dependencies=[Depends(admin_guard)])
async def ui_plugins_package(digest: str = Path(pattern=r"^[0-9a-f]{64}$")):
    try:
        return nocache_json(await asyncio.to_thread(store.review, digest))
    except PluginRefused as exc:
        return _refusal(exc)


@router.post("/api/ui-plugins/install", dependencies=WRITE_GUARDS)
async def ui_plugins_install(body: InstallBody):
    orch = get_orch()
    if not orch:
        return _unavailable()
    try:
        asked = await asyncio.to_thread(store.request_install, orch, body.package_sha256)
    except PluginRefused as exc:
        return _refusal(exc)
    return nocache_json({"ok": True, "status": "pending_approval", "task_id": asked.pop("pending"), **asked}, status_code=202)


@router.patch("/api/ui-plugins/{ident}", dependencies=WRITE_GUARDS)
async def ui_plugins_switch(body: SwitchBody, ident: str = Path(pattern=ID)):
    try:
        row = await asyncio.to_thread(store.switch, get_orch(), ident, enabled=body.enabled, permission=body.permission,
                                      on=bool(body.on))
    except PluginRefused as exc:
        return _refusal(exc)
    if body.enabled is False:
        frame.close_frames(ident)
    return nocache_json({"ok": True, "plugin": row})


@router.delete("/api/ui-plugins/{ident}", dependencies=WRITE_GUARDS)
async def ui_plugins_remove(ident: str = Path(pattern=ID)):
    try:
        gone = await asyncio.to_thread(store.remove, get_orch(), ident)
    except PluginRefused as exc:
        return _refusal(exc)
    frame.close_frames(ident)
    return nocache_json({"ok": True, **gone})


@router.post("/api/ui-plugins/{ident}/open", dependencies=WRITE_GUARDS)
async def ui_plugins_open(body: OpenBody, ident: str = Path(pattern=ID)):
    try:
        return nocache_json(await asyncio.to_thread(frame.open_frame, ident, body.base))
    except PluginRefused as exc:
        return _refusal(exc)


@router.get("/api/ui-plugins/{ident}/read/{fact}", dependencies=[Depends(admin_guard)])
async def ui_plugins_read(ident: str = Path(pattern=ID), fact: str = Path(pattern=r"^[a-z.]{1,40}$")):
    try:
        return nocache_json({"value": await asyncio.to_thread(frame.read, get_orch(), ident, fact)})
    except PluginRefused as exc:
        return _refusal(exc)


@router.get("/ui-plugins/frame/{ticket}/{what:path}")
async def ui_plugins_frame(request: Request, ticket: str = Path(max_length=64), what: str = Path(max_length=200)):
    """A document or file of an open frame. The ticket is the credential; no sign-in is read."""
    answer = await asyncio.to_thread(frame.serve, ticket, what)
    if answer is None:
        if not await asyncio.to_thread(frame.is_open, ticket):     # a wrong or ended ticket leaves a row (H512)
            audit_door(request, "plugin_frame", ok=False)
        return nocache_json({"error": "not_found"}, status_code=404)
    return Response(answer.body, media_type=answer.media_type, headers={
        "Content-Security-Policy": answer.policy, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "X-DNS-Prefetch-Control": "off",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), display-capture=(), fullscreen=(), clipboard-read=(), "
                              "clipboard-write=()"})


__all__ = ["router"]
