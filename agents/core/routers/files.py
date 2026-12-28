"""The HUD's Files panel — the owner's file browser over approved folders (G21 · H142).

Owner/admin only (``admin_guard``) on every route, reads included: a listing is a view of
the owner's disk. Writes also need this origin (``integrations_setup.same_origin_write``:
a browser-marked cross-site request is refused and a POST must be JSON); the upload is a
``PUT`` with a raw body, which no page can send cross-origin without a pre-check. Every
rule — approved folders, the credential denylist, no links, no hard links, the size caps —
lives in ``agents/core/file_browser.py``; a refusal is a bounded reason, never an echo.

* ``GET  /api/files/roots`` — the approved folders (opaque ids) and the limits.
* ``GET  /api/files/list?root=&path=`` — one folder; denied names hidden and counted.
* ``GET  /api/files/read?root=&path=`` — a text preview (256 KiB at most).
* ``GET  /api/files/media?root=&path=`` — a picture, sound or video to show in the page (50 MiB at most), its
  type told by the content; never an SVG or a page, which could carry a script.
* ``GET  /api/files/download?root=&path=`` — the bytes, as an attachment
  (``application/octet-stream``, ``nosniff``), within ``JARVIS_FILE_BROWSER_MAX_BYTES``.
* ``PUT  /api/files/upload?root=&path=&name=`` — a new file. A taken name is a 409 with the file that is
  there, a mark of it and a free name; sent again with ``replace=<mark>`` it takes the place of exactly that
  file, which goes to the trash, and with ``keep_both=true`` it takes a free name.
* ``POST /api/files/mkdir`` — a new folder; never replaces one (409).
* ``POST /api/files/reveal`` — opens the folder of a file in the file manager of the hub's own computer;
  only for a browser on that computer (``browser_session.on_this_machine``).
* ``POST /api/files/rename`` / ``/move`` / ``/trash`` / ``/delete`` — **never applied here**: a
  ``files.rename`` / ``.move`` / ``.trash`` / ``.delete`` card at the approval queue's irreversible tier,
  answered 202 ``{"pending": task id}`` (an identical card already waiting is answered
  instead); 503 when no approval queue can take it.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core import file_browser as fb
from agents.core import os_reveal
from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard
from agents.core.routers.integrations_setup import same_origin_write
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.files")

router = APIRouter(tags=["files"])

WRITE_GUARDS = [Depends(admin_guard), Depends(same_origin_write)]
_ROOT = Query(..., min_length=1, max_length=32)
_PATH = Query("", max_length=fb.MAX_REL_CHARS)


class FilesTargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    root: StrictStr = Field(min_length=1, max_length=32)
    path: StrictStr = Field(min_length=1, max_length=fb.MAX_REL_CHARS)


class FilesMkdirBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    root: StrictStr = Field(min_length=1, max_length=32)
    path: StrictStr = Field("", max_length=fb.MAX_REL_CHARS)
    name: StrictStr = Field(min_length=1, max_length=fb.MAX_NAME_CHARS)


class FilesRenameBody(FilesTargetBody):
    new_name: StrictStr = Field(min_length=1, max_length=fb.MAX_NAME_CHARS)


class FilesMoveBody(FilesTargetBody):
    to_root: StrictStr = Field(min_length=1, max_length=32)
    to_path: StrictStr = Field("", max_length=fb.MAX_REL_CHARS)
    on_conflict: Literal["ask", "keep_both", "replace"] = "ask"


class FilesRevealBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    root: StrictStr = Field(min_length=1, max_length=32)
    path: StrictStr = Field("", max_length=fb.MAX_REL_CHARS)


def _on_the_hubs_computer(request: Request) -> bool:
    from agents.core.routers._deps import _web
    from agents.core.security.browser_session import on_this_machine

    web = _web()
    return on_this_machine(request, loopback=web._real_client_host(request) in web._LOCALHOSTS)


def _refusal(exc: fb.FileBrowserError):
    return nocache_json(exc.payload(), status_code=exc.status)


@router.get("/api/files/roots", dependencies=[Depends(admin_guard)])
async def files_roots(request: Request):
    """The approved folders the browser may show, and its limits. ``reveal`` says whether this very
    browser can open one of them in the file manager (it runs on the hub's own computer)."""
    found = await asyncio.to_thread(fb.roots)
    reveal = _on_the_hubs_computer(request) and await asyncio.to_thread(os_reveal.missing) is None
    return nocache_json({"roots": [r.view() for r in found], **fb.standing(), "max_bytes": fb.max_bytes(),
                         "preview_bytes": fb.PREVIEW_BYTES, "configured_by": fb.DIRS_ENV, "reveal": reveal})


@router.get("/api/files/list", dependencies=[Depends(admin_guard)])
async def files_list(root: str = _ROOT, path: str = _PATH):
    try:
        return nocache_json(await asyncio.to_thread(fb.list_dir, root, path))
    except fb.FileBrowserError as exc:
        return _refusal(exc)


@router.get("/api/files/read", dependencies=[Depends(admin_guard)])
async def files_read(root: str = _ROOT, path: str = _PATH):
    try:
        return nocache_json(await asyncio.to_thread(fb.read_preview, root, path))
    except fb.FileBrowserError as exc:
        return _refusal(exc)


@router.get("/api/files/media", dependencies=[Depends(admin_guard)])
async def files_media(root: str = _ROOT, path: str = _PATH):
    """The bytes of a picture, sound or video, for the preview. As a document of its own it can do nothing."""
    try:
        shown, kind = await asyncio.to_thread(fb.prepare_show, root, path)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    try:
        await fb.audit(get_orch(), f"showed {shown.size} bytes from {shown.root.label}", "file_browser_preview")
    except BaseException:
        shown.close()
        raise
    from starlette.background import BackgroundTask

    return StreamingResponse(shown.chunks(), media_type=kind, background=BackgroundTask(shown.close), headers={
        "Content-Disposition": "inline", "Content-Length": str(shown.size), "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "no-store"})


@router.get("/api/files/download", dependencies=[Depends(admin_guard)])
async def files_download(root: str = _ROOT, path: str = _PATH):
    try:
        download = await asyncio.to_thread(fb.prepare_download, root, path)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    try:
        await fb.audit(get_orch(), f"downloaded {download.size} bytes from {download.root.label}",
                       "file_browser_download")
    except BaseException:
        download.close()
        raise
    safe = download.name.encode("ascii", "replace").decode("ascii").replace('"', "_")
    headers = {
        "Content-Disposition": f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(download.name)}",
        "Content-Length": str(download.size),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    from starlette.background import BackgroundTask

    return StreamingResponse(download.chunks(), media_type="application/octet-stream", headers=headers,
                             background=BackgroundTask(download.close))


def _kernel_may_replace(name: str) -> None:
    """The kill switch and the Action Kernel may refuse a replace (``file.write``). The owner's own
    click with the file's mark is the approval, so an answer that only asks for one passes."""
    from agents.core.kernel import Action, Verdict, kernel_enabled
    from agents.core.kernel.binding import make_action_kernel

    orch = get_orch()
    if not kernel_enabled() or orch is None:
        return
    try:
        decision = make_action_kernel(orch)(Action(
            kind="file.write", agent="owner", title=f"Replace {name}", payload={"op": "write"}, origin="manual"))
        allowed = decision.verdict in (Verdict.GRANT, Verdict.QUEUE)
    except Exception:  # noqa: BLE001 — a gate that fails is a refusal
        logger.warning("the kernel check of a file replace failed closed", exc_info=True)
        allowed = False
    if not allowed:
        raise fb.FileBrowserError("stopped")


@router.put("/api/files/upload", dependencies=WRITE_GUARDS)
async def files_upload(request: Request, root: str = _ROOT, path: str = _PATH,
                       name: str = Query(..., min_length=1, max_length=fb.MAX_NAME_CHARS),
                       replace: str | None = Query(None, min_length=32, max_length=32, pattern="^[0-9a-f]+$"),
                       keep_both: bool = False):
    """A new file from the raw request body. It replaces a file only when *replace* is the mark of that very
    file, which the 409 for the taken name gave out: the owner saw it and said yes."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > fb.max_bytes():
        return _refusal(fb.FileBrowserError("too_large"))
    try:
        if replace is not None:
            await asyncio.to_thread(_kernel_may_replace, name)
        upload = await asyncio.to_thread(partial(fb.Upload, root, path, name, replaces=replace, keep_both=keep_both))
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    try:
        async for chunk in request.stream():
            if chunk:
                upload.write(chunk)
        result = await asyncio.to_thread(upload.commit)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    finally:
        await asyncio.to_thread(upload.close)
    kept = "; the file it replaced is in the trash" if result.get("replaced_kept_in") else ""
    await fb.audit(get_orch(), f"uploaded {result['size']} bytes into {upload.root.label}{kept}",
                   "file_browser_upload")
    return nocache_json({"ok": True, **result}, status_code=201)


@router.post("/api/files/mkdir", dependencies=WRITE_GUARDS)
async def files_mkdir(body: FilesMkdirBody):
    try:
        result = await asyncio.to_thread(fb.make_dir, body.root, body.path, body.name)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    await fb.audit(get_orch(), f"created a folder in {result['root']}", "file_browser_mkdir")
    return nocache_json({"ok": True, **result}, status_code=201)


async def _queue(kind: str, request: dict):
    """One card per identical request: an equal one already waiting is answered instead."""
    from agents.core.autonomy import irreversible

    orch = get_orch()
    for task in await asyncio.to_thread(irreversible.pending, orch, kind):
        payload = getattr(task, "payload", None) or {}
        if all(payload.get(k) == request["payload"].get(k)
               for k in ("op", "root_id", "path", "new_name", "target", "source", "dest_root_id", "dest_path", "replaces")):
            return nocache_json({"pending": int(task.id), "existing": True}, status_code=202)
    queued = irreversible.enqueue(orch, kind, **request)
    if "pending" not in queued:
        return nocache_json({"error": "approval_queue_unavailable", "reason": queued.get("refused"),
                             "detail": queued.get("detail")
                             or "a rename, a move or a delete needs the approval queue; nothing was changed"},
                            status_code=503)
    await fb.audit(orch, f"{kind} requested (task {queued['pending']}): {request['payload']['path']}",
                   "file_browser_request")
    return nocache_json({**queued, "preview": request["preview"]}, status_code=202)


@router.post("/api/files/delete", dependencies=WRITE_GUARDS)
async def files_delete(body: FilesTargetBody):
    """Queue a delete for the owner's decision; nothing is deleted on this request."""
    try:
        request = await asyncio.to_thread(fb.delete_request, body.root, body.path)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    return await _queue(fb.KIND_DELETE, request)


@router.post("/api/files/trash", dependencies=WRITE_GUARDS)
async def files_trash(body: FilesTargetBody):
    """Queue a move to the trash of the hub's computer for the owner's decision."""
    try:
        request = await asyncio.to_thread(fb.trash_request, body.root, body.path)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    return await _queue(fb.KIND_TRASH, request)


@router.post("/api/files/reveal", dependencies=WRITE_GUARDS)
async def files_reveal(body: FilesRevealBody, request: Request):
    """Show the file in the file manager of the hub's own computer, to the person sitting at it."""
    try:
        if not _on_the_hubs_computer(request):
            raise fb.FileBrowserError("not_this_computer")
        path = await asyncio.to_thread(fb.shown_path, body.root, body.path)
        await asyncio.to_thread(os_reveal.reveal, path)
    except os_reveal.NoDesktop as exc:
        return _refusal(fb.FileBrowserError("no_desktop", because=str(exc)))
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    return nocache_json({"ok": True})


@router.post("/api/files/rename", dependencies=WRITE_GUARDS)
async def files_rename(body: FilesRenameBody):
    """Queue a rename (same folder) for the owner's decision; nothing moves on this request."""
    try:
        request = await asyncio.to_thread(fb.rename_request, body.root, body.path, body.new_name)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    return await _queue(fb.KIND_RENAME, request)


@router.post("/api/files/move", dependencies=WRITE_GUARDS)
async def files_move(body: FilesMoveBody):
    """Queue a move to another approved folder for the owner's decision; nothing moves on this request.
    A taken name is a 409 that shows what is there, until ``on_conflict`` says what to do about it."""
    try:
        request = await asyncio.to_thread(fb.move_request, body.root, body.path, body.to_root, body.to_path,
                                          body.on_conflict)
    except fb.FileBrowserError as exc:
        return _refusal(exc)
    return await _queue(fb.KIND_MOVE, request)
