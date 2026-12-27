"""Backup / restore-drill endpoints (roadmap 0.14 · H23.8) — `/api/admin/backup`.

Operator-facing, **admin-guarded**: snapshot the data root, list snapshots, and
run a restore-drill (integrity-check a snapshot's DBs without touching live
data). An in-place *restore* (H010) is never applied by a request: `POST
/api/admin/backup/restore` only queues a `backup.restore` card at the approval
queue's irreversible tier (tier 3, `agents/core/autonomy/irreversible.py`). A human's
accept stages it and asks the hub to restart; serve.py applies it at the next boot
before any store opens. `DELETE /api/admin/backup/restore` withdraws a staged restore
(a stage also expires on its own). A backup name is resolved by matching the trusted backups
listing, so no request value reaches a path expression.

`POST /api/backup/download` is the one route here without the admin guard: it takes a one-use
ticket that `POST /api/admin/backup/download-ticket` issued to the owner a moment earlier, for
the browser that cannot send a header with a download it saves itself (H162).

Also hosts the destructive sibling `POST /api/admin/forget` (H23.9): a confirm-gated,
backup-first "forget me" purge of the user's structured content at rest.
"""

import asyncio
import logging
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from agents.core import backup as _backup
from agents.core import data_export as _export
from agents.core import data_purge as _purge
from agents.core.app_state import get_orch
from agents.core.routers._deps import _web, admin_guard, audit_door
from agents.core.routers.integrations_setup import same_origin_write
from agents.core.secrets import SecretStoreError
from agents.core.security import browser_session as _browser
from agents.core.security.download_ticket import TTL_SECONDS, DownloadTickets
from agents.core.security.store_scrub import scrub_stored_text
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.web")

router = APIRouter(tags=["backup"])

PLAIN_DOWNLOAD_REFUSED = ("this archive is not encrypted and holds your stored credentials; make a new "
                          "backup (new ones are encrypted) and download that one")


@router.get("/api/admin/backup", dependencies=[Depends(admin_guard)])
async def backup_list():
    """List local backup snapshots (newest first), a staged restore and the last outcome.

    ``pending_restore.state`` is ``waiting`` (applied at the next hub start), ``deferred``
    (``deferred_reason`` says why the last attempt was put off) or ``expired``.

    H010 review r7: an accepted restore is staged by this hub's worker on its next tick, so
    the listing also says how it will be applied without waiting for that: ``restart``
    (``self``/``manual``, as the restore request's 202), ``key_note`` (H253: the key a new
    archive is made with, which the owner must keep), ``not_included`` (what the owner has
    beside the data folder, which no backup holds), ``last_restore_note`` (the keys and hooks
    the last restore found in the archive and left out), ``stage_within_seconds`` (the
    worker's tick) and ``refused_restore`` (the newest accept the apply refused, if no
    restore was staged since)."""
    rows, last = _backup.list_backups(), _backup.last_restore()
    not_included = await asyncio.to_thread(_backup.not_in_any_backup)
    return nocache_json({"backups": rows, "not_included": not_included, "key_note": _backup.listing_key_note(rows),
                         "pending_restore": _backup.staged_restore_view(),
                         "last_restore": last,
                         "last_restore_note": _backup.left_out_note(last or {}),
                         "refused_restore": _backup.last_refused_restore(),
                         "restart": _restart_mode(),
                         "stage_within_seconds": _stage_within_seconds()})


@router.post("/api/admin/backup", dependencies=[Depends(admin_guard)])
async def backup_create(req: Request):
    """Create a consistent, encrypted snapshot of the data root. Body: {label?}.

    ``key_note`` in the answer names the key the owner must keep to open the archive (H253).
    500 ``backup_key_unwritable`` when no key is set and none can be kept."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    try:
        # tar+gzip (and optional encrypt) of the whole data root — blocking, so
        # offload it like the export sibling below or it freezes the event loop.
        result = await asyncio.to_thread(_backup.create_backup, label=scrub_stored_text(str((body or {}).get("label") or "")))
    except _backup.BackupKeyUnwritable as e:
        # H253: never a plain copy instead; the message names the directory and the way out.
        logger.warning("backup create refused: %s", e.strerror)
        return JSONResponse({"error": "backup_key_unwritable", "detail": e.strerror}, status_code=500)
    except (OSError, ValueError) as e:
        logger.warning("backup create failed: %s", e)
        return JSONResponse({"error": "backup failed"}, status_code=500)
    return nocache_json({"ok": True, **result})


def _undecryptable(error: SecretStoreError) -> JSONResponse:
    """422: this box holds no key that opens the archive (never which key, never its value)."""
    if isinstance(error, _backup.BackupKeyMissing):
        return JSONResponse({"error": "key_missing", "detail": error.reason}, status_code=422)
    return JSONResponse({"error": "wrong_key", "detail": "no backup key on this box opens the archive, "
                         "or the archive is damaged"}, status_code=422)


@router.post("/api/admin/backup/verify", dependencies=[Depends(admin_guard)])
async def backup_verify(req: Request):
    """Restore-drill a snapshot (integrity-check its DBs). Body: {name?} — newest if omitted."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    name = (body or {}).get("name")
    if not name:
        listing = _backup.list_backups()
        if not listing:
            return JSONResponse({"error": "no backups to verify"}, status_code=404)
        name = listing[0]["name"]
    # Resolve via the trusted listing — the request string never reaches a path.
    path = _backup.resolve_backup(name)
    if path is None:
        return JSONResponse({"error": "backup not found"}, status_code=404)
    try:
        # Extracts the full archive + integrity-checks every DB — blocking.
        report = await asyncio.to_thread(_backup.verify_backup, str(path))
    except SecretStoreError as e:
        return _undecryptable(e)
    except (OSError, ValueError) as e:
        logger.warning("backup verify failed: %s", e)
        return JSONResponse({"error": "verify failed"}, status_code=500)
    return nocache_json(report)


@router.post("/api/admin/backup/restore", dependencies=[Depends(admin_guard)])
async def backup_restore(req: Request):
    """Ask to restore a snapshot over the live data root. Body: {name, replace_credentials?, exact?}.

    H162 review: ``replace_credentials`` (strictly ``true``) also replaces the credential
    store (security/) and the hooks (hooks/) with the archive's copies; by default they stay
    as they are. The choice is on the card, and an uploaded archive's card says so.
    ``exact`` (strictly ``true``) also removes every file made since the backup; 422 for a quick
    snapshot, which does not say what those are. The answer repeats it.

    Answers 202 ``{"pending": task id}``: the restore waits for a human in the decision
    inbox at the irreversible tier (``nerva approvals accept <id>``); a card for the same
    archive already waiting is answered instead. 503 when no approval queue can take it
    — nothing is ever restored on this request alone.
    """
    # H010 review r5: the 202 also carries ``restart`` — ``self`` when this hub restarts
    # itself on the accept, ``manual`` when the owner must restart it (nerva backup restore).
    from agents.core.autonomy import irreversible

    try:
        body = await req.json()
    except Exception:
        body = {}
    name = (body or {}).get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not name:
        return JSONResponse({"error": "name is required (see GET /api/admin/backup)"}, status_code=400)
    replace = body.get("replace_credentials", False)
    if not isinstance(replace, bool):
        return JSONResponse({"error": "replace_credentials must be true or false"}, status_code=400)
    exact = body.get("exact", False)
    if not isinstance(exact, bool):
        return JSONResponse({"error": "exact must be true or false"}, status_code=400)
    try:
        request = await asyncio.to_thread(_backup.restore_request, name, replace, exact)
    except _backup.ExactNeedsFull as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    except FileNotFoundError:
        return JSONResponse({"error": "backup not found"}, status_code=404)
    except SecretStoreError as e:
        return _undecryptable(e)
    except (OSError, ValueError) as e:
        logger.warning("backup restore request failed: %s", e)
        return JSONResponse({"error": "the backup could not be drilled"}, status_code=422)
    if not request["preview"]["verify"]["ok"]:
        return JSONResponse({"error": "the backup failed its restore drill",
                             "verify": request["preview"]["verify"]}, status_code=422)
    orch, asked = get_orch(), {"exact": True} if exact else {}
    for task in await asyncio.to_thread(irreversible.pending, orch, _backup.APPROVAL_KIND):
        payload = getattr(task, "payload", None) or {}
        if (payload.get("name") == request["payload"]["name"]
                and (payload.get("replace_credentials") is True) == replace
                and (payload.get("exact") is True) == exact):
            return nocache_json({"pending": int(task.id), "existing": True, **asked,
                                "restart": _restart_mode()}, status_code=202)
    queued = irreversible.enqueue(orch, _backup.APPROVAL_KIND, **request)
    if "pending" not in queued:
        return JSONResponse({"error": "restore needs the approval queue", "reason": queued.get("refused"),
                             **({"detail": queued["detail"]} if queued.get("detail") else {})}, status_code=503)
    return nocache_json({**queued, **asked, "restart": _restart_mode()}, status_code=202)


def _restart_mode() -> str:
    """``self`` when this hub restarts itself on the accept, else ``manual`` (H010 r5)."""
    from agents.core import hub_restart

    return "self" if hub_restart.available() else "manual"


def _stage_within_seconds() -> int | None:
    """How long this hub's autonomy loop may take to stage an accepted restore (its tick)."""
    from agents.core.autonomy_coordinator import autonomy_tick_seconds

    orch = get_orch()
    if orch is None or not callable(getattr(orch, "get_setting", None)):
        return None
    try:
        return autonomy_tick_seconds(orch)
    except (TypeError, ValueError):
        return None


@router.delete("/api/admin/backup/restore", dependencies=[Depends(admin_guard)])
async def backup_restore_cancel():
    """Withdraw a staged in-place restore before it is applied (H010 review r2).

    200 ``{ok, cancelled}``; 404 when nothing is staged; 409 when the restore is being
    applied right now (it can no longer be withdrawn). Logged as ``cancelled`` in
    ``backups/restore-history.jsonl``."""
    result = await asyncio.to_thread(_backup.cancel_staged_restore, cancelled_by="api.admin")
    if result["ok"]:
        return nocache_json(result)
    status = 409 if result.get("reason") == "applying" else 404
    return JSONResponse({"error": "no staged restore to cancel" if status == 404
                         else "the restore is being applied and can no longer be cancelled",
                         **result}, status_code=status)


async def _not_cross_site(request: Request) -> None:
    """H162: a backup download carries every secret the data root holds, so a browser that
    says the request is cross-site (a link on another page) is refused outright."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="a backup download must come from this origin")


@router.get("/api/admin/backup/download",
            dependencies=[Depends(admin_guard), Depends(_not_cross_site)])
async def backup_download(name: str = Query(..., min_length=1, max_length=255)):
    """Download one listed backup archive as it is on disk (H162).

    The name is matched against the trusted listing and the entry's real location must be
    the backups directory (``resolve_backup_arg``: a listed entry that is a link to a file
    elsewhere names no backup), so no request value reaches a path; an encrypted archive
    stays encrypted. 404 for an unknown name.

    H253: 409 ``backup_not_encrypted`` for a plain archive. Whoever holds one can read the
    stored credentials, so it stays on this machine; it can still be restored from the list."""
    path, refusal = await asyncio.to_thread(_downloadable, name)
    return refusal or _archive_response(path)


def _downloadable(name: str) -> tuple:
    """``(path, None)`` of the listed archive called *name*, or ``(None, refusal)``.

    Both ways to download go through here. A path, or a link out of backups/, names no
    archive (404). A plain archive does not leave this machine (409, H253)."""
    path = None if "/" in name or "\\" in name or name.startswith(".") else _backup.resolve_backup_arg(name)
    if path is None:
        return None, JSONResponse({"error": "backup not found"}, status_code=404)
    if not _backup.is_encrypted_archive(path):
        return None, JSONResponse({"error": "backup_not_encrypted", "detail": PLAIN_DOWNLOAD_REFUSED},
                                  status_code=409)
    return path, None


def _archive_response(path) -> FileResponse:
    logger.info("backup download: %s", path.name)
    safe = path.name.encode("ascii", "replace").decode("ascii").replace('"', "_")
    return FileResponse(path, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(path.name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


DOWNLOAD_TICKETS = DownloadTickets()
_TICKET_FORM = re.compile(rb"ticket=([A-Za-z0-9_-]{43})")
_TICKET_FORM_MAX = 64


def _ticket_holder(request: Request) -> tuple:
    """The sign-in the admin guard has just admitted this request with."""
    web = _web()
    supplied = request.headers.get("x-admin-token", "")
    if web._admin_credential_ok(supplied):
        return ("credential", _browser.token_hash(supplied))
    if not supplied and web._owner_session_ok(request):
        return ("session", _browser.token_hash(_browser.cookie_token(request)))
    return ("this machine",)


def _holder_still_signed_in(request: Request, holder: tuple) -> bool:
    """Whether the sign-in a ticket was issued to still holds: the header credential is still
    valid, the same browser session is still open in the browser that asks, or the hub still
    has no owner credential and the caller is on its own machine."""
    web = _web()
    if holder[0] == "credential":
        return web._owner_credential_hash_valid(holder[1])
    if holder[0] == "session":
        cookie = _browser.cookie_token(request)
        if not cookie or _browser.token_hash(cookie) != holder[1]:
            return False
        session = _browser.get_session_store().resolve(cookie)
        return session is not None and web._owner_credential_hash_valid(session["cred_hash"])
    return not web._admin_configured() and web._real_client_host(request) in web._LOCALHOSTS


@router.post("/api/admin/backup/download-ticket",
             dependencies=[Depends(admin_guard), Depends(same_origin_write)])
async def backup_download_ticket(request: Request):
    """Issue a one-use ticket for one listed archive (H162). Body: {name}.

    For the browser that cannot send the owner's header with a download it saves itself: the
    page posts the ticket to ``POST /api/backup/download`` in a form. 200 ``{ticket,
    expires_in}``; 404 for a name that is not in the listing, 409 for a plain archive (H253).
    The ticket ends with the sign-in it was issued to, and is never logged."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not name:
        return JSONResponse({"error": "name is required (see GET /api/admin/backup)"}, status_code=400)
    path, refusal = await asyncio.to_thread(_downloadable, name)
    if refusal is not None:
        return refusal
    holder = await asyncio.to_thread(_ticket_holder, request)
    return nocache_json({"ticket": DOWNLOAD_TICKETS.issue(path.name, holder), "expires_in": TTL_SECONDS})


@router.post("/api/backup/download", dependencies=[Depends(_not_cross_site)])
async def backup_download_with_ticket(request: Request):
    """Download the archive a ticket was issued for (H162). Form body: ``ticket=…``, nothing else.

    The ticket is the credential, so this route has no owner guard. An unknown, used, expired or
    malformed ticket, one whose sign-in has ended and an archive that is gone all answer the
    same 404. A page of another site is refused before the ticket is looked at. Each ticket
    judged here leaves a row in the sign-in audit (H512)."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _TICKET_FORM_MAX:
            break
    form = _TICKET_FORM.fullmatch(body)
    ticket = DOWNLOAD_TICKETS.redeem(form.group(1).decode("ascii")) if form else None
    path = None
    admitted = ticket is not None and await asyncio.to_thread(_holder_still_signed_in, request, ticket.holder)
    audit_door(request, "backup", ok=admitted, supplied=bool(body))
    if admitted:
        path, _refusal = await asyncio.to_thread(_downloadable, ticket.name)
    if path is None:
        return nocache_json({"error": "this download link has expired or was already used"}, status_code=404)
    return _archive_response(path)


_UPLOAD_STATUS = {"too_large": 413, "empty": 400, "exists": 409, "key_missing": 422,
                  "unreadable": 422, "failed_drill": 422, "plaintext_refused": 422,
                  "wrong_key": 422, "no_space": 507}
_UPLOAD_BATCH = 1024 * 1024   # write in batches off the event loop, not one thread hop per chunk


@router.put("/api/admin/backup/upload",
            dependencies=[Depends(admin_guard), Depends(same_origin_write)])
async def backup_upload(request: Request):
    """Add an encrypted backup archive from elsewhere to the listing, as the raw body (H162).

    H162 review M1: only an archive encrypted with this box's backup key is accepted
    (Fernet is authenticated, so it proves the owner made it); a plaintext archive is
    refused with 422 ``plaintext_refused``, an archive the key does not open with
    ``wrong_key``, no key on this box with ``key_missing``. The archive is restore-drilled
    before it is listed (anything under backups/ fails the drill); a refused one is
    deleted. Free space is checked before the first byte (507 ``no_space``) and while
    streaming. 201 ``{ok, name, bytes, encrypted, origin, verify}``. Nothing is restored:
    restoring it is ``POST /api/admin/backup/restore``, whose card says it was uploaded.
    A PUT always passes the browser's CORS pre-check, and a cross-site write is refused
    (``same_origin_write``)."""
    declared_header = request.headers.get("content-length", "")
    declared = (int(declared_header) if declared_header.isascii() and declared_header.isdigit()
                else None)
    if declared is not None and declared > _backup.UPLOAD_MAX_BYTES:
        return JSONResponse({"error": "too_large", "max_bytes": _backup.UPLOAD_MAX_BYTES},
                            status_code=413)

    def refusal(e: "_backup.BackupUploadError") -> JSONResponse:
        body = {"error": e.reason, "max_bytes": _backup.UPLOAD_MAX_BYTES}
        if e.report:
            body["verify"] = {k: e.report.get(k) for k in ("ok", "problem", "file_count", "dbs")
                              if k in e.report}
        return JSONResponse(body, status_code=_UPLOAD_STATUS.get(e.reason, 422))

    try:
        upload = await asyncio.to_thread(_backup.BackupUpload, declared=declared)
    except _backup.BackupUploadError as e:
        return refusal(e)
    except OSError as e:
        logger.warning("backup upload could not start: %s", e)
        return JSONResponse({"error": "the backups directory is not writable"}, status_code=500)
    try:
        pending: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            if upload.size == 0 and not pending:
                await asyncio.to_thread(upload.write, chunk)   # the first bytes: plaintext check now
                continue
            pending.append(chunk)
            size += len(chunk)
            if size >= _UPLOAD_BATCH:
                await asyncio.to_thread(upload.write, b"".join(pending))
                pending, size = [], 0
        if pending:
            await asyncio.to_thread(upload.write, b"".join(pending))
        result = await asyncio.to_thread(upload.commit)
    except _backup.BackupUploadError as e:
        return refusal(e)
    except OSError as e:
        logger.warning("backup upload failed: %s", e)
        return JSONResponse({"error": "upload failed"}, status_code=500)
    finally:
        await asyncio.to_thread(upload.close)
    logger.info("backup uploaded: %s (%d bytes)", result["name"], result["bytes"])
    return nocache_json({"ok": True, **result}, status_code=201)


@router.get("/api/admin/backup/checkpoints", dependencies=[Depends(admin_guard)])
async def backup_checkpoints(limit: int = Query(20, ge=1, le=500)):
    """The owner's file checkpoints, read-only, for the backup section (H162).

    The same inventory ``/checkpoints list`` and ``nerva checkpoints list`` read; diff,
    restore and maintenance stay on those paths (a restore is its own approval card).
    503 when the inventory cannot be read."""
    from agents.core.checkpoint_commands import list_checkpoints

    try:
        result = await asyncio.to_thread(list_checkpoints, limit)
    except Exception:  # the inventory reads the owner's roots and the snapshot store
        logger.warning("checkpoint inventory unavailable", exc_info=True)
        return JSONResponse({"error": "checkpoint inventory unavailable"}, status_code=503)
    return nocache_json(result)


@router.get("/api/admin/backup/checkpoints/{checkpoint_id}/diff", dependencies=[Depends(admin_guard)])
async def backup_checkpoint_diff(checkpoint_id: str, project: str | None = Query(None, max_length=512)):
    """Read-only diff preview of one file/git checkpoint for the HUD inspector (H011)."""
    from agents.core.checkpoint_commands import diff_checkpoint

    try:
        result = await asyncio.to_thread(diff_checkpoint, checkpoint_id, project=project)
    except ValueError:
        return JSONResponse({"error": "invalid checkpoint identifier"}, status_code=400)
    except Exception:
        logger.warning("checkpoint diff unavailable", exc_info=True)
        return JSONResponse({"error": "checkpoint diff unavailable"}, status_code=503)
    if result.get("ok") is False and result.get("reason") in {"not_found", "unknown_checkpoint"}:
        return JSONResponse(result, status_code=404)
    return nocache_json(result)


@router.post("/api/admin/export", dependencies=[Depends(admin_guard)])
async def export_data(req: Request):
    """Write a portable JSON export of the user's content DBs (H23.9).

    Admin-guarded sibling of backup/forget. The export covers only user-content
    DBs (``data_export.EXPORT_DBS``) — never settings.db/secrets — so it is the
    data-portability counterpart to the destructive forget. The dump does blocking
    SQLite I/O, so it is offloaded off the event loop.
    """
    try:
        result = await asyncio.to_thread(_export.export_data)
    except (OSError, ValueError) as e:
        logger.warning("export failed: %s", e)
        return JSONResponse({"error": "export failed"}, status_code=500)
    return nocache_json({"ok": True, **result})


@router.post("/api/admin/forget", dependencies=[Depends(admin_guard)])
async def forget_data(req: Request):
    """Irreversibly erase the user's content (backup-first). Body: {confirm}.

    Requires an explicit ``{"confirm": "FORGET"}`` body in addition to the admin guard —
    a deliberate, hard-to-fat-finger acknowledgement. A snapshot is taken and verified
    before anything is deleted, so the purge is recoverable from the archive it just made.

    AUD-2: the purge now also clears the memory subsystem at rest (knowledge graph,
    entities, decay, embedding cache, conversation transcripts). Live in-memory stores
    are cleared first so a running orchestrator doesn't re-persist what is deleted.
    """
    try:
        body = await req.json()
    except Exception:
        body = {}
    if (body or {}).get("confirm") != "FORGET":
        return JSONResponse(
            {"error": 'forget requires confirmation — send {"confirm": "FORGET"}'},
            status_code=400,
        )
    # AUDIT-2c: the API's equivalent of the CLI's --no-backup. The route used to hardcode
    # backup_first=True, so a user who wanted deletion could not get deletion through the
    # product — the one path that matters for someone handing the box back. Still defaults
    # to True: an accidental forget with no way back is the worse failure.
    backup_first = (body or {}).get("backup_first", True)
    if not isinstance(backup_first, bool):
        return JSONResponse(
            {"error": "backup_first must be true or false"}, status_code=400,
        )
    from agents.core.routers._maintenance import refused_by_kernel

    refused = refused_by_kernel(req, "forget")      # H190: before anything is read or erased
    if refused is not None:
        return refused
    # Capture known session ids and clear live memory before the file purge.
    orch = get_orch()
    session_ids: list[str] = []
    if orch is not None:
        conv = getattr(getattr(orch, "memory", None), "conversation", None)
        if conv is not None:
            try:
                session_ids = list(getattr(conv, "sessions", {}).keys())
            except Exception:
                session_ids = []
    denied = _purge.purge_contract_denial(
        source="api.admin.forget",
        backup_first=backup_first,
        memory=True,
        session_count=len(session_ids),
    )
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    live_cleared: list[str] = []
    live_failed: list[str] = []
    if orch is not None:
        live_cleared, live_failed = await _purge.clear_live_memory(orch)
    try:
        # Backs up then deletes across the data root — blocking file/DB I/O.
        result = await asyncio.to_thread(
            _purge.purge_data, backup_first=backup_first, memory=True,
            session_ids=session_ids
        )
    except (OSError, ValueError, _purge.PurgeError) as e:
        logger.warning("forget purge failed: %s", e)
        return JSONResponse({"error": "forget failed"}, status_code=500)
    if orch is not None:
        live_failed += await asyncio.to_thread(_purge.keep_where_data_is_left, orch)
    # AUDIT-2: never report an unqualified success over data that survived. A wipe that
    # could not reach Qdrant or Neo4j used to be logged and dropped, so the response said
    # ok:true while every embedding was still on disk — an F5 (a claimed completed action
    # that did not complete) on the one operation where the user cannot check for
    # themselves. `ok` now reflects the whole forget, not just the file half.
    result["live_stores_cleared"] = live_cleared
    # MERGE, don't overwrite. `purge_data` already puts the files its sweep could not
    # erase into `not_erased` (and sets ok:false). This line used to assign
    # `live_failed` straight over that, so a run where the FILE sweep failed but the
    # live stores cleared cleanly reported `ok: false` with an empty `not_erased`
    # and no warning — the user was told something survived but not what, on the one
    # operation where they cannot go and check for themselves. That is the same
    # defect the comment above this block was written about, one line further down.
    file_failed = list(result.get("not_erased") or [])
    not_erased = file_failed + [s for s in live_failed if s not in file_failed]
    result["not_erased"] = not_erased
    if not_erased:
        result["ok"] = False
        parts = []
        if file_failed:
            parts.append("files the sweep could not erase")
        if live_failed:
            parts.append("live stores that could not be cleared")
        result["warning"] = (
            "SOME DATA WAS NOT ERASED — see not_erased (" + " and ".join(parts) + "). "
            "The listed items still hold your content."
        )
        logger.error("forget completed with surviving data: %s", not_erased)
    return nocache_json(result)
