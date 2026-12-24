"""F57 (A04): Multi-step quote-verified Deep Research report routes & Workshop card export."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from agents.core.acquisition.research import (
    DeepResearchBuilder,
    DeepResearchReportStore,
    ResearchError,
)
from agents.core.routers._deps import user_guard
from agents.core.web_helpers import MaskedRoute, nocache_json
from agents.core.workshop_studio import WorkshopStudioError, get_workshop_store

router = APIRouter(tags=["research-reports"], dependencies=[Depends(user_guard)],
                   route_class=MaskedRoute)      # H495

_REPORT_STORE: DeepResearchReportStore | None = None


def _report_store() -> DeepResearchReportStore:
    global _REPORT_STORE
    if _REPORT_STORE is None:
        _REPORT_STORE = DeepResearchReportStore()
    return _REPORT_STORE


class ResearchInputSourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str | None = Field(default=None, max_length=80)
    label: str = Field(..., min_length=1, max_length=140)
    text: str = Field(..., min_length=1, max_length=64_000)
    kind: Literal["vault", "file", "skill", "session"] = "vault"
    ref: str = Field(default="", max_length=260)


class ResearchClaimInputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: str = Field(default="", max_length=240)
    statement: str = Field(..., min_length=1, max_length=500)
    source_id: str = Field(..., min_length=1, max_length=140)
    quote: str = Field(..., min_length=1, max_length=1000)


class CreateDeepResearchReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=3, max_length=600)
    board_id: str | None = Field(default=None, max_length=80)
    sources: list[ResearchInputSourceModel] = Field(default_factory=list, max_length=24)
    claims: list[ResearchClaimInputModel] | None = Field(default=None, max_length=40)
    max_subqueries: int = Field(default=3, ge=1, le=5)


class ExportResearchToWorkshopBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    board_id: str = Field(..., min_length=1, max_length=80)
    card_title: str = Field(default="", max_length=140)
    col_span: Literal[1, 2] = 2
    pinned: bool = False


def _build_report_sync(body: CreateDeepResearchReportBody) -> dict[str, Any]:
    collected_sources: list[dict[str, Any]] = [s.model_dump() for s in body.sources]
    if body.board_id:
        ws_store = get_workshop_store()
        board = ws_store.get_board(body.board_id)
        for ref in board.get("context_refs") or []:
            excerpt = ref.get("excerpt")
            if isinstance(excerpt, str) and excerpt.strip():
                collected_sources.append(
                    {
                        "source_id": ref.get("source_id"),
                        "label": ref.get("label") or ref.get("ref") or "Board context",
                        "text": excerpt,
                        "kind": ref.get("kind") or "vault",
                        "ref": ref.get("ref") or "",
                    }
                )
    builder = DeepResearchBuilder(store=_report_store())
    claims_payload = [c.model_dump() for c in body.claims] if body.claims is not None else None
    return builder.build_report(
        question=body.question,
        sources=collected_sources,
        claims=claims_payload,
        max_subqueries=body.max_subqueries,
    )


def _export_to_workshop_sync(
    report_id: str,
    body: ExportResearchToWorkshopBody,
) -> dict[str, Any]:
    report = _report_store().get(report_id)
    if report is None:
        raise ResearchError("report_not_found")

    verified_sources: list[dict[str, Any]] = []
    for cit in report.get("citations") or []:
        if cit.get("status") in {"exact_match", "normalized_match"} and cit.get("start_line"):
            verified_sources.append(
                {
                    "source_id": cit["source_id"],
                    "sha256": cit.get("source_sha256", ""),
                    "label": cit.get("source_label", "Source"),
                    "quote": cit.get("matched_text") or cit.get("quote", ""),
                    "start_line": int(cit["start_line"]),
                    "end_line": int(cit["end_line"] or cit["start_line"]),
                }
            )

    summary = report.get("grounding_summary") or {}
    verified_num = int(summary.get("exact_match_count", 0)) + int(
        summary.get("normalized_match_count", 0)
    )
    total_num = int(summary.get("total_citations", 0))
    title = (body.card_title.strip() or f"Deep Research: {report['question']}")[:140]

    ws_store = get_workshop_store()
    card = ws_store.add_card(
        body.board_id,
        title=title,
        kind="markdown",
        content=report["markdown"],
        col_span=body.col_span,
        pinned=body.pinned,
        author="research:quote-verified",
        summary=f"Deep Research ({verified_num}/{total_num} verified quotes)",
        source_receipt={
            "report_id": report["report_id"],
            "grounding_summary": summary,
            "sources": verified_sources,
        },
    )
    return {
        "ok": True,
        "report_id": report["report_id"],
        "board_id": body.board_id,
        "card": card,
        "verified_citations_attached": len(verified_sources),
    }


@router.post("/api/research/reports")
async def create_research_report(body: CreateDeepResearchReportBody):
    try:
        report = await asyncio.to_thread(_build_report_sync, body)
        return nocache_json({"ok": True, "report": report}, status_code=201)
    except WorkshopStudioError as exc:
        return nocache_json({"ok": False, "error": exc.reason}, status_code=exc.status_code)
    except ResearchError as exc:
        reason = str(exc)
        status = 404 if reason == "report_not_found" else 400
        return nocache_json({"ok": False, "error": reason}, status_code=status)


@router.get("/api/research/reports")
async def list_research_reports(limit: int = Query(25, ge=1, le=100)):
    reports = await asyncio.to_thread(lambda: _report_store().list_reports(limit=limit))
    return nocache_json({"ok": True, "reports": reports})


@router.get("/api/research/reports/{report_id}")
async def get_research_report(report_id: str):
    report = await asyncio.to_thread(_report_store().get, report_id)
    if report is None:
        return nocache_json({"ok": False, "error": "report_not_found"}, status_code=404)
    return nocache_json({"ok": True, "report": report})


@router.post("/api/research/reports/{report_id}/to-workshop")
async def export_research_report_to_workshop(
    report_id: str,
    body: ExportResearchToWorkshopBody,
):
    try:
        result = await asyncio.to_thread(_export_to_workshop_sync, report_id, body)
        return nocache_json(result, status_code=201)
    except WorkshopStudioError as exc:
        return nocache_json({"ok": False, "error": exc.reason}, status_code=exc.status_code)
    except ResearchError as exc:
        reason = str(exc)
        status = 404 if reason == "report_not_found" else 400
        return nocache_json({"ok": False, "error": reason}, status_code=status)
