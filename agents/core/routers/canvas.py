"""Agent Canvas / A2UI endpoints (H12.18) — extracted from web.py (CLN-3)."""

import asyncio
import base64
import threading
import time
from functools import partial
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from agents.core.office_export import (
    EXCEL_MIME,
    PPTX_MIME,
    WORD_MIME,
    create_docx,
    create_pptx_from_markdown,
    create_xlsx,
)
from agents.core.canvas import POINTER_TYPES
from agents.core.pointer_tool import tips_refusal
from agents.core import chat_files, document_reading
from agents.core.env_config import env_flag
from agents.core.routers._deps import _web, admin_guard, user_guard

from agents.core.session_access import kept_apart, may_see
from agents.core.web_helpers import nocache_json, error_json, read_bounded_body
from agents.core.app_state import get_orch
from agents.core.workspace import extract


router = APIRouter(tags=["canvas"])

_canvas_store = None
_preview_slots = threading.BoundedSemaphore(2)
_blend_preview_slot = threading.BoundedSemaphore(1)
_OFFICE_BYTES = 8 * 1024 * 1024
_OFFICE_BASE64 = ((_OFFICE_BYTES + 2) // 3) * 4
_OFFICE_KINDS = ("docx", "xlsx", "pptx")
_PREVIEW_KINDS = tuple(sorted(ending[1:] for ending in document_reading.ENDINGS))
_PREVIEW_CHARS = 12_000
_PREVIEW_PARTS = 32


class OfficePreviewSegment(BaseModel):
    label: str
    text: str
    truncated: bool
    offset: int | None = None
    total_characters: int | None = None
    #: Which page, slide, sheet, cell or chapter it is, for a document that has numbered parts.
    number: int | None = None


class PreviewPages(BaseModel):
    unit: Literal["page", "slide", "sheet", "cell", "chapter"]
    total: int


class OfficePreview(BaseModel):
    kind: str
    segments: list[OfficePreviewSegment]
    total_segments: int
    #: The numbered parts of the document, when it has them.
    pages: PreviewPages | None = None
    #: What of the document is not in its text, in sentences.
    notes: list[str] | None = None


class BlenderPreview(BaseModel):
    kind: Literal["blend"]
    segments: list[OfficePreviewSegment]
    total_segments: int
    thumbnail_png: str | None = None


def _release_preview_slot(task: asyncio.Task, *, slots: threading.BoundedSemaphore) -> None:
    slots.release()
    if not task.cancelled():
        task.exception()  # retrieve an error if the HTTP caller disconnected


def _get_canvas():
    orch = get_orch()
    if orch is not None and getattr(orch, "canvas", None) is not None:
        return orch.canvas
    global _canvas_store
    if _canvas_store is None:
        from agents.core.canvas import CanvasStore
        _canvas_store = CanvasStore()
    return _canvas_store


def _theirs(el_id: str) -> bool:
    """Whether the caller may touch this element (H435): a guest only what a guest put there."""
    return not kept_apart() or may_see(_get_canvas().get(el_id))


class CanvasPostBody(BaseModel):
    agent: str = Field("agent", max_length=64)
    type: str = Field(..., max_length=32)
    payload: dict = Field(default_factory=dict)
    pinned: bool = False


class WordExport(BaseModel, extra="forbid"):
    format: Literal["docx"]
    text: str = Field(min_length=1, max_length=65536)


class ExcelExport(BaseModel, extra="forbid"):
    format: Literal["xlsx"]
    rows: list[Annotated[list[str], Field(max_length=64)]] = Field(min_length=1, max_length=1001)
    formulas: bool = False  # keep the cells inside the safe formula grammar as formulas


class PptxExport(BaseModel, extra="forbid"):
    format: Literal["pptx"]
    text: str = Field(min_length=1, max_length=65536)


class OfficeEdit(BaseModel, extra="forbid"):
    kind: Literal["docx", "xlsx", "pptx"]
    source_base64: str = Field(min_length=4, max_length=_OFFICE_BASE64)
    target: str = Field(min_length=1, max_length=2048)
    replacement: str = Field(max_length=8192)
    sheet: str | None = Field(default=None, min_length=1, max_length=200)
    formula_mode: bool = False


_EXPORT_BODY = TypeAdapter(Annotated[WordExport | ExcelExport | PptxExport, Field(discriminator="format")])


@router.post(
    "/api/canvas/export", dependencies=[Depends(user_guard)], response_class=Response,
    openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {
        "oneOf": [WordExport.model_json_schema(), ExcelExport.model_json_schema(), PptxExport.model_json_schema()],
    }}}}},
    responses={200: {"content": {mime: {"schema": {"type": "string", "format": "binary"}}
                                for mime in (WORD_MIME, EXCEL_MIME, PPTX_MIME)}}},
)
async def canvas_export(request: Request):
    """Download the supplied reply or table without storing its contents."""
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return nocache_json({"error": "Expected application/json"}, 415)
    raw = await read_bounded_body(request, 1024 * 1024)
    if raw is None:
        return nocache_json({"error": "Export request exceeds 1 MiB"}, 413)
    try:
        body = _EXPORT_BODY.validate_json(raw)
    except ValidationError:
        return nocache_json({"error": "Supply a Word reply, Excel table, or PowerPoint deck within the export limits"}, 422)

    try:
        if isinstance(body, WordExport):
            data = await asyncio.to_thread(create_docx, body.text)
            mime, filename = WORD_MIME, "Nerva reply.docx"
        elif isinstance(body, PptxExport):
            data = await asyncio.to_thread(create_pptx_from_markdown, body.text)
            mime, filename = PPTX_MIME, "Nerva slides.pptx"
        else:
            data = await asyncio.to_thread(create_xlsx, body.rows, allow_safe_formulas=body.formulas)
            mime, filename = EXCEL_MIME, "Nerva table.xlsx"
    except ValueError:
        return nocache_json({"error": "This content exceeds the format limits or contains unsupported characters"}, 422)
    except ModuleNotFoundError as exc:
        if exc.name != "docx":
            raise
        return nocache_json({"error": "The Word export dependency is unavailable"}, 503)
    return _office_download(data, mime, filename)


def _office_download(data: bytes, mime: str, filename: str) -> Response:
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
    })


@router.post(
    "/api/canvas/office-edit", dependencies=[Depends(user_guard)], response_class=Response,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": OfficeEdit.model_json_schema()},
    }}},
    responses={200: {"content": {mime: {"schema": {"type": "string", "format": "binary"}}
                                for mime in (WORD_MIME, EXCEL_MIME, PPTX_MIME)}}},
)
async def canvas_office_edit(request: Request):
    """Return an edited copy of a supplied Office file."""
    from agents.core.office_export import edit_office

    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return nocache_json({"error": "Expected application/json"}, 415)
    if not _preview_slots.acquire(blocking=False):
        return nocache_json({"error": "Office processing is busy"}, 429)
    processing = None
    try:
        raw = await read_bounded_body(request, _OFFICE_BASE64 + 128 * 1024)
        if raw is None:
            return nocache_json({"error": "Office edit exceeds the upload limit"}, 413)
        try:
            edit = OfficeEdit.model_validate_json(raw)
            source = base64.b64decode(edit.source_base64, validate=True)
        except ValueError:
            return nocache_json({"error": "Supply a valid Office file, target and replacement"}, 422)
        if len(source) > _OFFICE_BYTES:
            return nocache_json({"error": "Office file exceeds 8 MiB"}, 413)
        if edit.kind == "xlsx" and (edit.sheet is None or len(edit.sheet) > 31):
            return nocache_json({"error": "Select a worksheet for an Excel edit"}, 422)
        if edit.kind == "docx" and edit.sheet is not None:
            return nocache_json({"error": "Select a worksheet for an Excel edit"}, 422)
        if edit.formula_mode and edit.kind != "xlsx":
            return nocache_json({"error": "Formula mode is only available for Excel"}, 422)
        processing = asyncio.create_task(asyncio.to_thread(
            edit_office, source, edit.kind, edit.target, edit.replacement, edit.sheet, edit.formula_mode))
        processing.add_done_callback(partial(_release_preview_slot, slots=_preview_slots))
        try:
            data = await asyncio.shield(processing)
        except ModuleNotFoundError as exc:
            if exc.name != "lxml":
                raise
            return nocache_json({"error": "The Office editor is unavailable on this hub"}, 503)
        except ValueError as exc:
            problem = str(exc).casefold()
            reason = ("unsupported_office_feature" if any(word in problem for word in
                      ("active content", "external relationship", "dtd", "non-text", "structured",
                       "merged", "shared or array", "calculation chain", "unsafe")) else
                      "unsupported_formula" if "formula" in problem else "invalid_office_target")
            return nocache_json({"error": "Cannot edit that target. Choose unique text or an editable cell.",
                                 "reason": reason}, 422)
        mime = WORD_MIME if edit.kind == "docx" else PPTX_MIME if edit.kind == "pptx" else EXCEL_MIME
        return _office_download(data, mime, f"Nerva edited copy.{edit.kind}")
    finally:
        if processing is None:
            _preview_slots.release()


@router.post(
    "/api/canvas/office-preview", dependencies=[Depends(user_guard)],
    response_model=OfficePreview,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
    }}},
)
async def canvas_office_preview(request: Request, kind: str = Query(..., json_schema_extra={
    "enum": list(_PREVIEW_KINDS),
}), offset: int = 0, pages: str | None = None):
    """Read a document the owner chose, without saving it or sending it to a model. *kind* is its ending; one that
    Nerva does not read is answered with why (H576). *pages* ("3-7") picks pages, slides, sheets, cells or chapters,
    and *offset* reads on in a single one."""
    ending = f".{kind}"
    if ending not in document_reading.ENDINGS | document_reading.OTHER_ENDINGS:
        return _no_preview("Choose a document", f"Nerva reads {document_reading.READS}.")
    asked = document_reading.page_range(pages) if pages is not None else None
    if pages is not None and asked is None:
        return _no_preview("Invalid pages", "Write one number or a range, such as 3, 3-7 or 3- (to the end).")
    if offset < 0 or offset > extract.MAX_TEXT_CHARS or offset % _PREVIEW_CHARS or offset and ending in (
            document_reading.UNITS) and (asked is None or asked[0] != asked[1]):
        return nocache_json({"error": "Invalid preview offset"}, 422)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/octet-stream":
        return nocache_json({"error": "Expected application/octet-stream"}, 415)
    if not _preview_slots.acquire(blocking=False):
        return nocache_json({"error": "Office preview is busy"}, 429)
    processing = None
    try:
        data = await read_bounded_body(request, _OFFICE_BYTES)
        if data is None:
            return nocache_json({"error": "Office file exceeds 8 MiB"}, 413)
        try:
            found = document_reading.detect(f"document{ending}", data)
        except document_reading.Unsupported as why:
            return _no_preview("This document is not read", f"{str(why)[0].upper()}{str(why)[1:]}.")
        reader = (found or ending)[1:]          # an .xls can be a newer workbook under its old name
        if not data or ending in document_reading.ENDINGS and not found or (
                reader in _OFFICE_KINDS and not extract.content_matches(reader, data)):
            return nocache_json({"error": "Invalid Office file"}, 422)
        processing = asyncio.create_task(_read_upload(data, reader))
        processing.add_done_callback(partial(_release_preview_slot, slots=_preview_slots))
        try:
            reading = await asyncio.shield(processing)
        except extract.ExtractionError as exc:
            if exc.code == "no_text":
                return nocache_json({"error": "No readable content"}, 422)
            if exc.code == "too_much_text":
                return nocache_json({"error": "Office file contains too much text"}, 413)
            if exc.code == "timeout":
                return nocache_json({"error": "Office preview timed out"}, 503)
            return nocache_json({"error": "Invalid Office file"}, 422)
        except chat_files.FileRefused as why:
            return _no_preview("No readable content" if why.code == "file_no_text" else "This document is not read",
                               f"{str(why)[0].upper()}{str(why)[1:]}.", why.status)
        try:
            return nocache_json({"kind": kind, **_preview_of(reading, asked, offset)})
        except ValueError as why:
            return _no_preview("Invalid preview range", f"{str(why)[0].upper()}{str(why)[1:]}.")
    finally:
        if processing is None:
            _preview_slots.release()


def _no_preview(error: str, detail: str, status: int = 422) -> Response:
    return nocache_json({"error": error, "detail": detail}, status)


async def _read_upload(data: bytes, kind: str) -> chat_files.Reading:
    """The text that every door of Nerva reads in *data*. The Workspace reader goes first over what it knows: it holds
    an Office file to its limits, and runs where it can be killed when the owner set that."""
    if kind in _OFFICE_KINDS:
        await extract.extract_document(data, kind)
    elif kind == "pdf" and env_flag("NERVA_WORKSPACE_KILLABLE_EXTRACTION", False):
        try:
            await extract.extract_document(data, kind, ocr=False)
        except extract.ExtractionError as exc:
            if exc.code != "no_text":
                raise
    return await asyncio.to_thread(chat_files.read, f"document.{kind}", data, max_bytes=_OFFICE_BYTES, carried=None,
                                   keep=False)


def _preview_of(reading: chat_files.Reading, asked: tuple[int, int | None] | None, offset: int) -> dict:
    """The parts of a text that one look shows. ``ValueError`` when what was asked for is not there."""
    units = reading.units
    if units is None:
        if asked is not None:
            raise ValueError("this document has no numbered pages")
        parts, total, more = [(None, "Document", reading.text)], 1, {}
    else:
        first, last = units.clip(*(asked or (1, None)))
        raw = reading.text.encode("utf-8")
        parts, total, more = [], units.total, {"pages": {"unit": units.unit, "total": units.total}}
        for number in range(first, min(last, first + _PREVIEW_PARTS - 1) + 1):
            start, end = units.bytes_of(number, number)
            text = raw[start:end].decode("utf-8")
            heading = text.partition("\n")[0] if units.unit in ("sheet", "slide") else ""
            label = " ".join(heading.removeprefix("## ").removeprefix("Sheet: ").split())[:200].strip() or f"{units.unit.capitalize()} {number}"
            parts.append((number, label, text))
    if offset and offset >= len(parts[0][2]):
        raise ValueError("the text ends before that place")
    if reading.notes:
        more["notes"] = reading.notes
    return {"segments": [{
        "label": label, "text": text[offset:offset + _PREVIEW_CHARS], "truncated": len(text) > offset + _PREVIEW_CHARS,
        "offset": offset, "total_characters": len(text), **({"number": number} if number is not None else {}),
    } for number, label, text in parts], "total_segments": total, **more}


@router.post(
    "/api/canvas/blender-preview", dependencies=[Depends(admin_guard)], response_model=BlenderPreview,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
    }}},
)
async def canvas_blender_preview(request: Request):
    """Read the project's library inventory with the hub's installed Blender."""
    from agents.core import blender_preview

    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/octet-stream":
        return nocache_json({"error": "Expected application/octet-stream"}, 415)
    if not _blend_preview_slot.acquire(blocking=False):
        return nocache_json({"error": "Blender preview is busy"}, 429)
    processing = None
    try:
        data = await read_bounded_body(request, blender_preview.MAX_BYTES)
        if data is None:
            return nocache_json({"error": "Blender file exceeds 64 MiB"}, 413)
        if not data:
            return nocache_json({"error": "Empty Blender file"}, 422)
        processing = asyncio.create_task(asyncio.to_thread(blender_preview.preview_blend, data))
        processing.add_done_callback(partial(_release_preview_slot, slots=_blend_preview_slot))
        return nocache_json(await asyncio.shield(processing))
    except blender_preview.BlenderUnavailable:
        return nocache_json({"error": "Blender inspection is unavailable on this hub"}, 503)
    except blender_preview.BlenderPreviewError:
        return nocache_json({"error": "Could not inspect this Blender project"}, 422)
    finally:
        if processing is None:
            _blend_preview_slot.release()


@router.post(
    "/api/canvas/blender-export", dependencies=[Depends(admin_guard)], response_class=Response,
    openapi_extra={"requestBody": {"required": True, "content": {
        "text/plain": {"schema": {"type": "string"}},
    }}},
    responses={200: {"content": {"application/x-blender": {
        "schema": {"type": "string", "format": "binary"},
    }}}},
)
async def canvas_blender_export(request: Request):
    """Download a native editable Blender mesh from a bounded OBJ subset."""
    from agents.core import blender_export, blender_preview

    content_type, _, charset = request.headers.get("content-type", "").partition(";")
    if content_type.strip().lower() != "text/plain" or (charset and charset.strip().lower() != "charset=utf-8"):
        return nocache_json({"error": "Expected text/plain UTF-8 OBJ"}, 415)
    if not _blend_preview_slot.acquire(blocking=False):
        return nocache_json({"error": "Blender is busy"}, 429)
    processing = None
    try:
        data = await read_bounded_body(request, blender_export.MAX_BYTES)
        if data is None:
            return nocache_json({"error": "OBJ exceeds 256 KiB"}, 413)
        processing = asyncio.create_task(asyncio.to_thread(blender_export.export_obj, data))
        processing.add_done_callback(partial(_release_preview_slot, slots=_blend_preview_slot))
        result = await asyncio.shield(processing)
        return Response(result, media_type="application/x-blender", headers={
            "Content-Disposition": 'attachment; filename="Nerva model.blend"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        })
    except blender_preview.BlenderUnavailable:
        return nocache_json({"error": "Blender export is unavailable on this hub"}, 503)
    except blender_export.BlenderExportError as exc:
        return nocache_json({"error": str(exc)}, 422)
    except blender_export.BlenderBuildError:
        return nocache_json({"error": "Blender could not save this model"}, 503)
    finally:
        if processing is None:
            _blend_preview_slot.release()


@router.get("/api/canvas", dependencies=[Depends(user_guard)])
async def canvas_list(agent: Optional[str] = None):
    return nocache_json({"elements": [el for el in _get_canvas().list(agent) if may_see(el)]})


@router.get("/api/canvas/pointers", dependencies=[Depends(user_guard)])
async def canvas_pointers():
    """H309 — only the live tips and tours, with the hub's clock: what the HUD's pointer
    overlay polls, instead of the whole canvas every few seconds."""
    now = time.time()
    return nocache_json({"elements": [el for el in _get_canvas().pointers(now) if may_see(el)], "now": now})


@router.post("/api/canvas/post", dependencies=[Depends(user_guard)])
async def canvas_post(body: CanvasPostBody, request: Request):
    """Add a typed, sanitized element. Unsafe/unknown types are rejected (422).

    H309: a tip or a tour posted here is marked untrusted unless the owner (an admin
    credential) sent it; the payload has no say in that."""
    if body.type in POINTER_TYPES and (refused := await asyncio.to_thread(tips_refusal)):     # H663
        return nocache_json({"error": refused["detail"], "reason": refused["reason"]}, status_code=409)
    untrusted = not _web()._web_principal(request).admin
    try:
        return nocache_json(_get_canvas().post(body.agent, body.type, body.payload,
                                                    pinned=body.pinned, untrusted=untrusted))
    except ValueError as e:
        return error_json(e, 422, "invalid or unsupported canvas element")


@router.post("/api/canvas/{el_id}/pin", dependencies=[Depends(user_guard)])
async def canvas_pin(el_id: str, pinned: bool = True):
    el = _get_canvas().pin(el_id, pinned) if _theirs(el_id) else None
    return nocache_json(el or {"error": "not found"}, status_code=200 if el else 404)


@router.delete("/api/canvas/{el_id}", dependencies=[Depends(user_guard)])
async def canvas_remove(el_id: str):
    ok = _theirs(el_id) and _get_canvas().remove(el_id)
    return nocache_json({"removed": ok}, status_code=200 if ok else 404)


@router.post("/api/canvas/clear", dependencies=[Depends(user_guard)])
async def canvas_clear(agent: Optional[str] = None, keep_pinned: bool = True):
    if kept_apart():
        theirs = [el for el in _get_canvas().list(agent) if may_see(el) and not (keep_pinned and el.get("pinned"))]
        return nocache_json({"removed": sum(_get_canvas().remove(el["id"]) for el in theirs)})
    return nocache_json({"removed": _get_canvas().clear(agent, keep_pinned=keep_pinned)})
