"""Bounded search and exact read-only reopening for saved Workshop material."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json
from agents.core.workshop_studio import WorkshopStudioError, WorkshopStudioStore, get_workshop_store

router = APIRouter(tags=["workshop"], dependencies=[Depends(user_guard)])


def _boards(store: WorkshopStudioStore) -> list[dict[str, Any]]:
    # One bounded snapshot (at most MAX_BOARDS); never index or read a referenced path.
    with store._lock:
        state = store._load_unlocked()
        return [store._present_board(board) for board in state["boards"]]


def _snippet(text: str, needle: str) -> str:
    offset = text.casefold().find(needle)
    if offset < 0:
        return text[:180]
    return text[max(0, offset - 60):offset + len(needle) + 100][:180]


def search_workshop(store: WorkshopStudioStore, query: str, limit: int = 20) -> dict[str, Any]:
    needle = query.strip().casefold()
    if not needle or len(query) > 120 or not 1 <= limit <= 30:
        raise WorkshopStudioError("invalid_search", 400)
    hits: list[dict[str, Any]] = []
    for board in _boards(store):
        board_id = board["id"]
        if needle in " ".join((board_id, board["title"], board.get("goal", ""))).casefold():
            hits.append({"kind": "project", "board_id": board_id, "title": board["title"],
                         "snippet": _snippet(board.get("goal") or board["title"], needle),
                         "updated_at": board["updated_at"]})
        for ref in board.get("context_refs", []):
            if not ref.get("source_id"):
                continue  # Metadata-only references have no reopenable content.
            searchable = " ".join((ref.get("source_id", ""), ref.get("ref", ""), ref.get("label", ""), ref.get("excerpt", "")))
            if needle in searchable.casefold():
                hits.append({"kind": "source", "board_id": board_id, "source_id": ref.get("source_id"),
                             "title": ref.get("label") or ref.get("ref", ""), "snippet": _snippet(searchable, needle),
                             "updated_at": board["updated_at"]})
        for card in board.get("cards", []):
            versions = card.get("versions", [])
            for ver in versions:
                receipt_text = " ".join(" ".join((source.get("source_id", ""), source.get("label", ""),
                                                     source.get("ref", ""))) for source in ver.get("source_receipt", {}).get("sources", []))
                searchable = " ".join((card["id"], card["title"], ver.get("content", ""), receipt_text))
                if needle in searchable.casefold():
                    hits.append({"kind": "artifact", "board_id": board_id, "card_id": card["id"],
                                 "version": ver["version"], "title": card["title"],
                                 "snippet": _snippet(ver.get("content", "") if needle in ver.get("content", "").casefold() else searchable, needle),
                                 "updated_at": ver.get("created_at", board["updated_at"])})
    hits.sort(key=lambda hit: hit["updated_at"], reverse=True)
    return {"hits": hits[:limit], "truncated": len(hits) > limit}


def inspect_workshop(store: WorkshopStudioStore, board_id: str, *, card_id: str | None = None,
                     version: int | None = None, source_id: str | None = None) -> dict[str, Any]:
    if card_id and source_id or version is not None and not card_id:
        raise WorkshopStudioError("invalid_inspection", 400)
    board = store.get_board(board_id)
    if source_id:
        source = next((ref for ref in board.get("context_refs", []) if ref.get("source_id") == source_id), None)
        if source is None:
            raise WorkshopStudioError("source_not_found", 404)
        used_by = [{"card_id": card["id"], "title": card["title"], "version": ver["version"]}
                   for card in board.get("cards", []) for ver in card.get("versions", [])
                   if any(cite.get("source_id") == source_id for cite in ver.get("source_receipt", {}).get("sources", []))]
        return {"kind": "source", "board_id": board_id, "source": source, "used_by": used_by[:50],
                "used_by_truncated": len(used_by) > 50}
    if card_id:
        card = next((item for item in board.get("cards", []) if item["id"] == card_id), None)
        if card is None:
            raise WorkshopStudioError("card_not_found", 404)
        versions = card.get("versions", [])
        chosen = next((item for item in versions if item["version"] == version), None) if version is not None else versions[-1]
        if chosen is None:
            raise WorkshopStudioError("version_not_found", 404)
        linked = [{"card_id": other["id"], "title": other["title"], "relationship": link.get("label", "relates")}
                  for link in board.get("links", []) for other in board.get("cards", [])
                  if (link.get("from_card_id") == card_id and other["id"] == link.get("to_card_id"))
                  or (link.get("to_card_id") == card_id and other["id"] == link.get("from_card_id"))]
        return {"kind": "artifact", "board_id": board_id, "board_title": board["title"],
                "card_id": card_id, "title": card["title"], "card_kind": card["kind"],
                "version": chosen["version"], "versions": [item["version"] for item in versions],
                "content": chosen["content"], "author": chosen.get("author", ""),
                "dependencies": {"sources": chosen.get("source_receipt", {}).get("sources", []), "cards": linked}}
    return {"kind": "project", "board_id": board_id, "title": board["title"], "goal": board.get("goal", ""),
            "artifacts": [{"card_id": card["id"], "title": card["title"],
                           "latest_version": card["versions"][-1]["version"]} for card in board.get("cards", [])],
            "sources": [{key: value for key, value in ref.items() if key != "excerpt"}
                        for ref in board.get("context_refs", [])]}


@router.get("/api/workshop/search")
async def workshop_search(query: str = Query(..., min_length=1, max_length=120), limit: int = Query(20, ge=1, le=30)):
    try:
        result = await asyncio.to_thread(search_workshop, get_workshop_store(), query, limit)
    except WorkshopStudioError as exc:
        return JSONResponse({"ok": False, "error": exc.reason}, status_code=exc.status_code)
    return nocache_json({"ok": True, **result})


@router.get("/api/workshop/inspect")
async def workshop_inspect(board_id: str, card_id: str | None = None, version: int | None = Query(None, ge=1),
                           source_id: str | None = None):
    try:
        item = await asyncio.to_thread(inspect_workshop, get_workshop_store(), board_id,
                                       card_id=card_id, version=version, source_id=source_id)
    except WorkshopStudioError as exc:
        return JSONResponse({"ok": False, "error": exc.reason}, status_code=exc.status_code)
    return nocache_json({"ok": True, "item": item})
