"""HTTP routes for the Nerva Visual Workshop (`/api/workshop/*`, HUD `/v2/workshop`)."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json
from agents.core.workshop_studio import (
    STYLE_PRESETS,
    WorkshopStudioError,
    get_workshop_store,
)

logger = logging.getLogger("jarvis.workshop_studio")

router = APIRouter(tags=["workshop"], dependencies=[Depends(user_guard)])


class ContextRefModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["vault", "file", "skill", "session"] = "vault"
    ref: str = Field(..., min_length=1, max_length=260)
    label: str = Field(default="", max_length=120)


class BoardLinkModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default="", max_length=64)
    from_card_id: str = Field(..., min_length=1, max_length=64)
    to_card_id: str = Field(..., min_length=1, max_length=64)
    label: str = Field(default="relates", max_length=60)


class CreateBoardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=140)
    goal: str = Field(default="", max_length=600)
    instructions: str = Field(default="", max_length=2000)
    style_preset: Literal["architect", "visual", "concise", "audit", "custom"] = "architect"
    context_refs: list[ContextRefModel] = Field(default_factory=list, max_length=24)


class UpdateBoardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=140)
    goal: str | None = Field(default=None, max_length=600)
    instructions: str | None = Field(default=None, max_length=2000)
    style_preset: Literal["architect", "visual", "concise", "audit", "custom"] | None = None
    context_refs: list[ContextRefModel] | None = Field(default=None, max_length=24)
    links: list[BoardLinkModel] | None = Field(default=None, max_length=120)


class CreateCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=140)
    kind: Literal["diagram", "data", "markdown", "code", "checklist", "note"] = "markdown"
    content: str = Field(default="", max_length=64_000)
    col_span: Literal[1, 2] = 1
    pinned: bool = False
    summary: str = Field(default="Initial version", max_length=200)
    link_from_card_id: str | None = Field(default=None, max_length=64)
    link_label: str = Field(default="derives", max_length=60)


class UpdateCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=140)
    kind: Literal["diagram", "data", "markdown", "code", "checklist", "note"] | None = None
    content: str | None = Field(default=None, max_length=64_000)
    col_span: Literal[1, 2] | None = None
    pinned: bool | None = None
    summary: str = Field(default="", max_length=200)
    rollback_to_version: int | None = Field(default=None, ge=1, le=10_000)
    resolve_open_comments: bool = False


class CommentMutationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    anchor: str = Field(default="general", max_length=120)
    text: str = Field(default="", max_length=1000)
    resolve_comment_id: str | None = Field(default=None, max_length=64)
    resolved: bool = True


class RefineBoardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(..., min_length=1, max_length=2000)
    card_id: str | None = Field(default=None, max_length=64)
    new_card_title: str = Field(default="", max_length=140)
    target_kind: Literal["diagram", "data", "markdown", "code", "checklist", "note"] | None = None
    link_from_card_id: str | None = Field(default=None, max_length=64)
    agent: str = Field(default="jarvis", min_length=1, max_length=64)
    resolve_comments: bool = True


def _err(exc: WorkshopStudioError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": exc.reason}, status_code=exc.status_code)


def _strip_code_fence(reply: str, kind: str) -> str:
    text = (reply or "").strip()
    if kind in {"diagram", "data", "code"} and text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).strip()
    return text


@router.get("/api/workshop/boards")
async def workshop_list_boards():
    store = get_workshop_store()
    boards = await asyncio.to_thread(store.list_boards)
    return nocache_json({
        "ok": True,
        "boards": boards,
        "style_presets": list(STYLE_PRESETS.values()),
    })


@router.post("/api/workshop/boards")
async def workshop_create_board(body: CreateBoardBody):
    store = get_workshop_store()
    try:
        board = await asyncio.to_thread(
            store.create_board,
            title=body.title,
            goal=body.goal,
            instructions=body.instructions,
            style_preset=body.style_preset,
            context_refs=[r.model_dump() for r in body.context_refs],
        )
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "board": board}, status_code=201)


@router.get("/api/workshop/boards/{board_id}")
async def workshop_get_board(board_id: str):
    store = get_workshop_store()
    try:
        board = await asyncio.to_thread(store.get_board, board_id)
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "board": board})


@router.put("/api/workshop/boards/{board_id}")
async def workshop_update_board(board_id: str, body: UpdateBoardBody):
    store = get_workshop_store()
    patch = body.model_dump(exclude_none=True)
    try:
        board = await asyncio.to_thread(store.update_board, board_id, patch)
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "board": board})


@router.delete("/api/workshop/boards/{board_id}")
async def workshop_delete_board(board_id: str):
    store = get_workshop_store()
    try:
        res = await asyncio.to_thread(store.delete_board, board_id)
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json(res)


@router.post("/api/workshop/boards/{board_id}/cards")
async def workshop_create_card(board_id: str, body: CreateCardBody):
    store = get_workshop_store()
    try:
        card = await asyncio.to_thread(
            store.add_card,
            board_id,
            title=body.title,
            kind=body.kind,
            content=body.content,
            col_span=body.col_span,
            pinned=body.pinned,
            summary=body.summary,
            link_from_card_id=body.link_from_card_id,
            link_label=body.link_label,
        )
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "card": card}, status_code=201)


@router.put("/api/workshop/boards/{board_id}/cards/{card_id}")
async def workshop_update_card(board_id: str, card_id: str, body: UpdateCardBody):
    store = get_workshop_store()
    patch = body.model_dump(exclude_none=True)
    try:
        card = await asyncio.to_thread(store.update_card, board_id, card_id, patch)
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "card": card})


@router.delete("/api/workshop/boards/{board_id}/cards/{card_id}")
async def workshop_delete_card(board_id: str, card_id: str):
    store = get_workshop_store()
    try:
        res = await asyncio.to_thread(store.delete_card, board_id, card_id)
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json(res)


@router.get("/api/workshop/boards/{board_id}/cards/{card_id}/diff")
async def workshop_diff_card(
    board_id: str,
    card_id: str,
    from_v: int | None = Query(default=None, ge=1),
    to_v: int | None = Query(default=None, ge=1),
):
    store = get_workshop_store()
    try:
        diff = await asyncio.to_thread(
            store.diff_card_versions, board_id, card_id, from_v=from_v, to_v=to_v
        )
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "diff": diff})


@router.post("/api/workshop/boards/{board_id}/cards/{card_id}/comments")
async def workshop_mutate_comment(board_id: str, card_id: str, body: CommentMutationBody):
    store = get_workshop_store()
    try:
        card = await asyncio.to_thread(
            store.mutate_comment, board_id, card_id, body.model_dump(exclude_none=True)
        )
    except WorkshopStudioError as exc:
        return _err(exc)
    return nocache_json({"ok": True, "card": card})


@router.post("/api/workshop/boards/{board_id}/refine")
async def workshop_refine_board(board_id: str, body: RefineBoardBody):
    """Compile Context Lens + Style Preset + Margin Comments and co-create/refine a card."""
    store = get_workshop_store()
    try:
        compiled = await asyncio.to_thread(
            store.compile_refinement_prompt,
            board_id,
            instruction=body.instruction,
            card_id=body.card_id,
            target_kind=body.target_kind,
        )
    except WorkshopStudioError as exc:
        return _err(exc)

    orch = get_orch()
    synthesized = ""
    author = f"agent:{body.agent}"
    basis = "live_agent"
    if orch is not None and callable(getattr(orch, "handle_input", None)):
        try:
            reply = await orch.handle_input(
                compiled["prompt"],
                channel="web",
                agent_override=body.agent,
            )
            if isinstance(reply, str) and reply.strip() and not reply.strip().startswith("[LLM unavailable"):
                synthesized = _strip_code_fence(reply, compiled["kind"])
        except Exception:
            logger.debug("workshop refine fell back to deterministic local synthesis", exc_info=True)

    if not synthesized:
        synthesized = store.synthesize_local_fallback(compiled, body.instruction)
        author = "workshop-local-synth"
        basis = "local_synthesis"

    try:
        if body.card_id:
            card = await asyncio.to_thread(
                store.update_card,
                board_id,
                body.card_id,
                {
                    "content": synthesized,
                    "author": author,
                    "summary": body.instruction[:140],
                    "force_version": True,
                    "resolve_open_comments": body.resolve_comments,
                },
            )
        else:
            title = body.new_card_title.strip() or body.instruction.strip()[:64] or "Generated Artifact"
            card = await asyncio.to_thread(
                store.add_card,
                board_id,
                title=title,
                kind=compiled["kind"],
                content=synthesized,
                author=author,
                summary=body.instruction[:140],
                link_from_card_id=body.link_from_card_id,
                link_label="generated",
            )
        board = await asyncio.to_thread(store.get_board, board_id)
    except WorkshopStudioError as exc:
        return _err(exc)

    return nocache_json({
        "ok": True,
        "basis": basis,
        "author": author,
        "card": card,
        "board": board,
    })
