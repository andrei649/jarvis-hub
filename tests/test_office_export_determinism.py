"""Byte-identical determinism and OOXML round-trip validity for all Office exports."""

from __future__ import annotations

import hashlib
import time
import zipfile
from io import BytesIO
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.office_export import (
    _OFFICE_ZIP_DATE,
    create_docx,
    create_pptx,
    create_pptx_from_markdown,
    create_xlsx,
    create_xlsx_from_markdown,
    create_xlsx_workbook,
    edit_office,
)
from agents.core.workspace import extract


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _assert_deterministic_ooxml_zip(first: bytes, second: bytes) -> list[str]:
    assert first == second
    assert _sha256(first) == _sha256(second)
    with zipfile.ZipFile(BytesIO(first)) as zf_a, zipfile.ZipFile(BytesIO(second)) as zf_b:
        assert zf_a.testzip() is None
        assert zf_b.testzip() is None
        names_a = zf_a.namelist()
        assert names_a == zf_b.namelist()
        assert names_a, "archive must contain OOXML members"
        for info_a, info_b in zip(zf_a.infolist(), zf_b.infolist(), strict=True):
            assert info_a.date_time == _OFFICE_ZIP_DATE
            assert info_b.date_time == _OFFICE_ZIP_DATE
            assert info_a.compress_type == zipfile.ZIP_DEFLATED
            assert zf_a.read(info_a.filename) == zf_b.read(info_b.filename)
        for name in names_a:
            if name.endswith((".xml", ".rels")):
                ET.fromstring(zf_a.read(name))
    return names_a


def test_direct_office_exports_produce_byte_identical_sha256_across_time_boundaries(monkeypatch):
    # Advance simulated wall-clock across multiple DOS 2-second timestamp boundaries.
    clock = [1_767_225_600.0]

    def ticking_clock() -> float:
        clock[0] += 3.25
        return clock[0]

    monkeypatch.setattr(zipfile.time, "time", ticking_clock)

    docx_md = (
        "# Quarterly Summary\n\n"
        "Paragraph with **highlighted** figure and plain text.\n\n"
        "- [x] Verified ledger\n"
        "- [ ] Pending sign-off\n\n"
        "> Quoted note for review.\n\n"
        "| Code | Value |\n| --- | --- |\n| A-10 | 250.00 |\n"
    )
    xlsx_rows = [
        ["SKU", "Quantity", "Unit Price", "Formula"],
        ["A-10", "4", "25.50", "=SUM(B2:B2)"],
        ["B-20", "2", "15.00", "=CMD|' /C calc'!A0"],
    ]
    workbook_sheets = [
        ("North", [["Item", "Q1", "Q2", "Total"], ["Desk", "120", "180", "=SUM(B2:C2)"]]),
        ("South", [["Item", "Q1"], ["Chair", "95"]]),
    ]
    xlsx_md = (
        "## Revenue\n\n"
        "| Month | Amount |\n| --- | --- |\n| Jan | 100 |\n| Feb | 150 |\n| Sum | =SUM(B2:B3) |\n"
    )
    pptx_slides = [
        {"title": "Overview", "bullets": ["First point", (1, "Nested detail")], "notes": "Intro speaker note"},
        {"title": "Metrics", "bullets": ["Target: 99.5%"]},
    ]
    pptx_md = (
        "# Slide One\n\n"
        "- Alpha bullet\n"
        "  - Beta nested\n\n"
        "> Speaker note for slide one\n\n"
        "---\n\n"
        "# Slide Two\n\n"
        "- Gamma item\n"
    )

    builders = [
        ("docx", lambda: create_docx(docx_md)),
        ("xlsx", lambda: create_xlsx(xlsx_rows)),
        ("xlsx", lambda: create_xlsx(xlsx_rows, freeze_header=True, bold_header=True, allow_safe_formulas=True)),
        ("xlsx", lambda: create_xlsx_workbook(workbook_sheets, allow_safe_formulas=True)),
        ("xlsx", lambda: create_xlsx_from_markdown(xlsx_md)),
        ("pptx", lambda: create_pptx(pptx_slides)),
        ("pptx", lambda: create_pptx_from_markdown(pptx_md)),
    ]

    for kind, build in builders:
        first = build()
        second = build()
        names = _assert_deterministic_ooxml_zip(first, second)
        assert "[Content_Types].xml" in names and "_rels/.rels" in names
        parsed = extract.extract_bytes(first, kind)
        assert parsed.char_count > 0

        if kind == "docx":
            doc = Document(BytesIO(first))
            assert doc.paragraphs[0].text == "Quarterly Summary"
            assert [[c.text for c in r.cells] for r in doc.tables[0].rows] == [["Code", "Value"], ["A-10", "250.00"]]


def test_real_wall_clock_delay_keeps_docx_xlsx_and_pptx_sha256_identical():
    docx_a = create_docx("# Report\n\nDeterministic **export** check.")
    xlsx_a = create_xlsx([["Item", "Count"], ["Binders", "12"]], bold_header=True, freeze_header=True)
    pptx_a = create_pptx_from_markdown("# Deck\n\n- Bullet one\n- Bullet two\n> Note text")

    # Cross an actual wall-clock >2s DOS ZIP timestamp boundary.
    time.sleep(2.1)

    docx_b = create_docx("# Report\n\nDeterministic **export** check.")
    xlsx_b = create_xlsx([["Item", "Count"], ["Binders", "12"]], bold_header=True, freeze_header=True)
    pptx_b = create_pptx_from_markdown("# Deck\n\n- Bullet one\n- Bullet two\n> Note text")

    _assert_deterministic_ooxml_zip(docx_a, docx_b)
    _assert_deterministic_ooxml_zip(xlsx_a, xlsx_b)
    _assert_deterministic_ooxml_zip(pptx_a, pptx_b)


@pytest.mark.parametrize(
    ("kind", "payload", "edit_target", "sheet"),
    [
        ("docx", {"format": "docx", "text": "# Memo\n\nReplaceable token HERE."}, "Replaceable token HERE.", None),
        ("xlsx", {"format": "xlsx", "rows": [["Name", "Amount"], ["Alpha", "42"]], "formulas": True}, "B2", "Sheet1"),
        ("pptx", {"format": "pptx", "text": "# First\n\n- Slide token HERE\n\n# Second\n\n- Stable"}, "Slide token HERE", "Slide 1"),
    ],
)
def test_canvas_export_endpoint_is_deterministic_and_roundtrips_through_edit_and_extract(
    monkeypatch, kind, payload, edit_target, sheet
):
    ticks = [1_767_300_000.0]

    def advance() -> float:
        ticks[0] += 4.0
        return ticks[0]

    monkeypatch.setattr(zipfile.time, "time", advance)
    client = TestClient(web.app)

    resp_a = client.post("/api/canvas/export", json=payload)
    resp_b = client.post("/api/canvas/export", json=payload)
    assert resp_a.status_code == 200 and resp_b.status_code == 200
    _assert_deterministic_ooxml_zip(resp_a.content, resp_b.content)

    # Exported package remains editable and extractable without corruption.
    edited_a = edit_office(resp_a.content, kind, edit_target, "UPDATED-99", sheet=sheet)
    edited_b = edit_office(resp_b.content, kind, edit_target, "UPDATED-99", sheet=sheet)
    _assert_deterministic_ooxml_zip(edited_a, edited_b)

    extracted = extract.extract_bytes(edited_a, kind)
    joined = "\n".join(seg.text for seg in extracted.segments)
    assert "UPDATED-99" in joined
