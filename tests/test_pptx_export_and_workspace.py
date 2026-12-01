"""Tests for zero-dependency .pptx export, Canvas preview, and Workspace extraction."""
from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.document_formats import extract_structured_document
from agents.core.office_export import PPTX_MIME, create_pptx, create_pptx_from_markdown
from agents.core.workspace import extract
from agents.core.workspace.extract import ExtractionError
from tests.fixtures.workspace import samples


def test_create_pptx_roundtrips_through_b2_and_workspace_extract():
    deck = create_pptx([
        {
            "title": "Planul Trimestrial Q4",
            "bullets": [
                "Obiectivul 1: stabilitate CI 100%",
                "  Sub-punct cu diacritice: ăâîșț 🚀",
                "Obiectivul 2: latență locală sub 50 ms",
            ],
            "notes": "Menționează rezultatele pe RTX 5090.\nFără costuri cloud.",
        },
        {
            "title": "Arhitectura Securității",
            "bullets": ["TaintedStr & TaintedDict", "Windows Job containment"],
        },
    ])

    assert extract.content_matches("pptx", deck)
    assert not extract.content_matches("docx", deck)
    assert not extract.content_matches("xlsx", deck)
    assert not extract.content_matches("pptx", samples.build_docx())
    assert not extract.content_matches("pptx", samples.build_xlsx())

    # Roundtrip via B2 local document reader
    b2 = extract_structured_document(".pptx", io.BytesIO(deck))
    assert b2 is not None
    assert b2.units_total == 2 and b2.units_read == 2
    assert "Planul Trimestrial Q4" in b2.pages[0]
    assert "ăâîșț" in b2.pages[0]
    assert "RTX 5090" in b2.pages[0]
    assert "Arhitectura Securității" in b2.pages[1]

    # Roundtrip via hardened Workspace extractor
    ws_ext = extract.extract_bytes(deck, "pptx")
    assert ws_ext.page_count == 2
    assert [seg.page for seg in ws_ext.segments] == [1, 2]
    assert "## Slide 1: Planul Trimestrial Q4" in ws_ext.segments[0].text
    assert "- Obiectivul 1: stabilitate CI 100%" in ws_ext.segments[0].text
    assert "### Speaker Notes" in ws_ext.segments[0].text
    assert "RTX 5090" in ws_ext.segments[0].text
    assert "## Slide 2: Arhitectura Securității" in ws_ext.segments[1].text


def test_create_pptx_from_markdown_splits_headings_hrules_and_notes():
    md = (
        "# Introducere Nerva\n"
        "- Primul avantaj\n"
        "  - Sub-detaliu\n"
        "> Note: Salută audiența la început.\n\n"
        "---\n\n"
        "## Etape Următoare\n"
        "1. Verificare locală\n"
        "2. Lansare controlată\n"
        "### Speaker Notes\n"
        "- Confirmă bugetul înainte de pasul 2\n"
    )
    deck = create_pptx_from_markdown(md)
    ws_ext = extract.extract_bytes(deck, "pptx")
    assert ws_ext.page_count == 2
    assert "Introducere Nerva" in ws_ext.segments[0].text
    assert "Salută audiența" in ws_ext.segments[0].text
    assert "Etape Următoare" in ws_ext.segments[1].text
    assert "Confirmă bugetul" in ws_ext.segments[1].text


def test_create_pptx_rejects_invalid_shapes_and_control_chars():
    with pytest.raises(ValueError, match="1..64"):
        create_pptx([])
    with pytest.raises(ValueError, match="1..64"):
        create_pptx([{"title": f"S{i}"} for i in range(65)])
    with pytest.raises(ValueError, match="title, bullets, or notes"):
        create_pptx([{"title": "   ", "bullets": []}])
    with pytest.raises(ValueError, match="invalid"):
        create_pptx([{"title": "Bad\x00Title"}])
    with pytest.raises(ValueError, match="invalid"):
        create_pptx_from_markdown("   ")


def test_workspace_pptx_rejects_xxe_dtd_and_empty_slides():
    deck = create_pptx([{"title": "Safe"}])
    tampered = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(deck), "r") as src, zipfile.ZipFile(tampered, "w") as dst:
        for item in src.infolist():
            raw = src.read(item.filename)
            if item.filename == "ppt/slides/slide1.xml":
                raw = (
                    b'<?xml version="1.0" encoding="UTF-8"?>'
                    b'<!DOCTYPE foo [<!ENTITY xxe "secret">]>'
                    b'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                    b"&xxe;</p:sld>"
                )
            dst.writestr(item, raw)

    with pytest.raises(ExtractionError) as caught:
        extract.extract_bytes(tampered.getvalue(), "pptx")
    assert caught.value.code == "invalid_file"


def test_canvas_export_and_office_preview_support_pptx():
    client = TestClient(web.app)
    export_res = client.post(
        "/api/canvas/export",
        json={"format": "pptx", "text": "# Prezentare Test\n- Punct A\n- Punct B\n\n## Slide Doi\n- Punct C"},
    )
    assert export_res.status_code == 200
    assert export_res.headers["content-type"] == PPTX_MIME
    assert 'filename="Nerva slides.pptx"' in export_res.headers["content-disposition"]

    preview_res = client.post(
        "/api/canvas/office-preview",
        params={"kind": "pptx"},
        content=export_res.content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert preview_res.status_code == 200
    body = preview_res.json()
    assert body["kind"] == "pptx"
    assert body["total_segments"] == 2
    assert body["segments"][0]["label"] == "Slide 1: Prezentare Test"
    assert "Punct A" in body["segments"][0]["text"]
    assert body["segments"][1]["label"] == "Slide 2: Slide Doi"

    import base64

    edit_res = client.post(
        "/api/canvas/office-edit",
        json={
            "kind": "pptx",
            "source_base64": base64.b64encode(export_res.content).decode(),
            "target": "Punct A",
            "replacement": "Punct A Revizuit",
            "sheet": body["segments"][0]["label"],
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.headers["content-type"].startswith(PPTX_MIME)
    assert 'filename="Nerva edited copy.pptx"' in edit_res.headers["content-disposition"]
    edited_preview = extract.extract_bytes(edit_res.content, "pptx")
    assert "Punct A Revizuit" in edited_preview.segments[0].text
    assert "Punct C" in edited_preview.segments[1].text
