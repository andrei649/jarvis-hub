"""F57 (A04): Multi-step quote-verified Deep Research report builder & Workshop card export tests."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from agents.core.acquisition.research import (
    DeepResearchBuilder,
    DeepResearchReportStore,
    QuoteGroundingVerifier,
)
from agents.core.routers import research_reports
from agents.core.workshop_studio import WorkshopStudioStore


def test_quote_grounding_verifier_distinguishes_exact_normalized_and_unverified_quotes():
    source_text = (
        "Line 1: Nerva enforces local-first routing.\n"
        "Line 2: “Action Kernel”   validates every external mutation; zero silent cloud calls.\n"
        "Line 3: SQLite WAL retains receipts across restarts.\n"
    )

    exact = QuoteGroundingVerifier.verify_quote(
        "SQLite WAL retains receipts across restarts.",
        source_text,
    )
    assert exact["status"] == "exact_match"
    assert exact["start_line"] == 3
    assert exact["end_line"] == 3
    assert source_text[exact["start_offset"] : exact["end_offset"]] == (
        "SQLite WAL retains receipts across restarts."
    )

    normalized = QuoteGroundingVerifier.verify_quote(
        '"action kernel" validates every external mutation, zero silent cloud calls.',
        source_text,
    )
    assert normalized["status"] == "normalized_match"
    assert normalized["start_line"] == 2
    assert normalized["end_line"] == 2
    assert "Action Kernel" in normalized["matched_text"]

    unverified = QuoteGroundingVerifier.verify_quote(
        "Nerva uploads raw screenshots to external cloud storage by default.",
        source_text,
    )
    assert unverified == {
        "status": "unverified_quote",
        "start_offset": None,
        "end_offset": None,
        "start_line": None,
        "end_line": None,
        "matched_text": "",
    }


def test_deep_research_builder_decomposes_subqueries_and_persists_across_store_restart(tmp_path):
    store_dir = tmp_path / "research_reports"
    store_a = DeepResearchReportStore(store_dir)
    builder = DeepResearchBuilder(store=store_a, clock=lambda: 1733550000.0)

    subqueries = builder.decompose_subqueries(
        "How does FileScope isolate local repos; and how does WriteBack gate GitHub PR drafts?",
        max_subqueries=3,
    )
    assert len(subqueries) == 3
    assert "FileScope" in subqueries[0]
    assert "WriteBack" in subqueries[1]

    report = builder.build_report(
        question="Verify Nerva security boundaries",
        sources=[
            {
                "label": "Security Spec",
                "text": (
                    "FileScope rejects paths outside allowed roots.\n"
                    "WriteBack queues draft PR requests at ask autonomy tier.\n"
                ),
            }
        ],
        claims=[
            {
                "section": "Filesystem Containment",
                "statement": "FileScope blocks out-of-root paths",
                "source_id": "Security Spec",
                "quote": "FileScope rejects paths outside allowed roots.",
            },
            {
                "section": "WriteBack Governance",
                "statement": "WriteBack requires human ask approval",
                "source_id": "Security Spec",
                "quote": "writeback   queues draft PR requests at ask autonomy tier.",
            },
            {
                "section": "Hallucination Probe",
                "statement": "Unverified claim kept transparent",
                "source_id": "Security Spec",
                "quote": "WriteBack pushes directly to production without approval.",
            },
        ],
    )

    assert report["live_network_llm_calls"] == 0
    assert report["grounding_summary"] == {
        "total_citations": 3,
        "exact_match_count": 1,
        "normalized_match_count": 1,
        "unverified_quote_count": 1,
        "verified_ratio": 0.6667,
    }
    assert "[UNVERIFIED QUOTE]" in report["markdown"]

    # Simulate hub restart with a fresh store instance pointed at the same directory.
    store_b = DeepResearchReportStore(store_dir)
    reloaded = store_b.get(report["report_id"])
    assert reloaded is not None
    assert reloaded["report_id"] == report["report_id"]
    assert reloaded["grounding_summary"]["verified_ratio"] == 0.6667


@pytest.mark.asyncio
async def test_research_reports_router_builds_from_board_sources_and_exports_workshop_card(
    monkeypatch,
    tmp_path,
):
    rep_store = DeepResearchReportStore(tmp_path / "reports")
    ws_store = WorkshopStudioStore(tmp_path / "workshop_studio.json")

    source_body = (
        "Alpha architecture: SQLite FTS5 powers local recall.\n"
        "Beta governance: Browser takeover fences agent steps with HTTP 409.\n"
    )
    board = ws_store.create_board(
        title="Parity Research Board",
        goal="Evaluate local-first research grounding",
        context_refs=[
            {
                "kind": "vault",
                "ref": "notes/architecture.md",
                "label": "Architecture Note",
                "excerpt": source_body,
            }
        ],
    )

    monkeypatch.setattr(research_reports, "_report_store", lambda: rep_store)
    monkeypatch.setattr(research_reports, "get_workshop_store", lambda: ws_store)

    app = FastAPI()
    app.include_router(research_reports.router)
    app.dependency_overrides[research_reports.user_guard] = lambda: None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        created = await client.post(
            "/api/research/reports",
            json={
                "question": "How do local recall and browser takeover work?",
                "board_id": board["id"],
                "max_subqueries": 2,
            },
        )
        assert created.status_code == 201
        rep = created.json()["report"]
        report_id = rep["report_id"]
        assert rep["grounding_summary"]["exact_match_count"] >= 1

        listed = await client.get("/api/research/reports")
        assert listed.status_code == 200
        assert listed.json()["reports"][0]["report_id"] == report_id

        fetched = await client.get(f"/api/research/reports/{report_id}")
        assert fetched.status_code == 200
        assert fetched.json()["report"]["question"] == "How do local recall and browser takeover work?"

        exported = await client.post(
            f"/api/research/reports/{report_id}/to-workshop",
            json={"board_id": board["id"], "card_title": "Verified Architecture Report"},
        )
        assert exported.status_code == 201
        payload = exported.json()
        assert payload["verified_citations_attached"] >= 1
        card = payload["card"]
        assert card["title"] == "Verified Architecture Report"
        receipt = card["versions"][0]["source_receipt"]
        assert receipt["report_id"] == report_id
        assert receipt["sources"][0]["start_line"] in {1, 2}
        assert len(receipt["sources"][0]["sha256"]) == 64
