"""B3 — Richer Word (.docx) and multi-sheet/formula-safe Excel (.xlsx) exports."""
from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from docx import Document

from agents.core.office_export import (
    create_docx,
    create_xlsx,
    create_xlsx_from_markdown,
    create_xlsx_workbook,
)

S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def test_docx_supports_nested_bullets_taskboxes_blockquotes_and_hrules():
    md = (
        "# Plan de Livrare\n\n"
        "> Notă importantă pentru revizie.\n\n"
        "- [x] Primul pas finalizat\n"
        "- [ ] Al doilea pas în lucru\n"
        "  - Sub-punct indentat cu **detalii**\n\n"
        "---\n\n"
        "Concluzie finală."
    )
    doc = Document(BytesIO(create_docx(md)))
    texts = [p.text for p in doc.paragraphs]
    assert "Plan de Livrare" in texts[0]
    assert any("Notă importantă pentru revizie." in p.text and any(r.italic for r in p.runs) for p in doc.paragraphs)
    assert any("☑ Primul pas finalizat" in p.text for p in doc.paragraphs)
    assert any("☐ Al doilea pas în lucru" in p.text for p in doc.paragraphs)
    nested = next(p for p in doc.paragraphs if "Sub-punct indentat" in p.text)
    assert nested.style.name in {"List Bullet 2", "List Bullet"}
    assert any(r.bold and r.text == "detalii" for r in nested.runs)


def test_xlsx_workbook_supports_multiple_sheets_frozen_bold_header_and_allowlisted_formulas():
    data = create_xlsx_workbook(
        [
            (
                "Venituri: Q1/2026",
                [
                    ["Produs", "Ianuarie", "Februarie", "Total"],
                    ["Licențe", "1200", "1500", "=SUM(B2:C2)"],
                    ["Suport", "400", "500", "=sum(B3:C3)"],
                    ["Medie", "=AVERAGE(B2:B3)", "=AVERAGE(C2:C3)", "=CMD|' /C calc'!A0"],
                ],
            ),
            (
                "Venituri: Q1/2026",  # duplicate/unsafe chars sanitized & deduplicated
                [["Notă", "Valoare"], ["Plafon", "5000"]],
            ),
        ],
        freeze_header=True,
        bold_header=True,
        allow_safe_formulas=True,
    )
    with ZipFile(BytesIO(data)) as zf:
        names = set(zf.namelist())
        assert {"xl/workbook.xml", "xl/styles.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"} <= names
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_names = [el.attrib["name"] for el in wb.findall(f"{S}sheets/{S}sheet")]
        assert sheet_names == ["Venituri_ Q1_2026", "Venituri_ Q1_2026 (2)"]

        s1 = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        pane = s1.find(f"{S}sheetViews/{S}sheetView/{S}pane")
        assert pane is not None and pane.attrib["state"] == "frozen" and pane.attrib["ySplit"] == "1"

        cells = {c.attrib["r"]: c for c in s1.iter(f"{S}c")}
        # Header cells carry bold style s="1"
        assert cells["A1"].attrib.get("s") == "1"
        # Safe allowlisted formulas become <f> elements
        assert cells["D2"].find(f"{S}f").text == "SUM(B2:C2)"
        assert cells["D3"].find(f"{S}f").text == "SUM(B3:C3)"
        assert cells["B4"].find(f"{S}f").text == "AVERAGE(B2:B3)"
        # Dangerous DDE/command payload stays inert inlineStr text!
        assert cells["D4"].attrib.get("t") == "inlineStr"
        assert cells["D4"].find(f"{S}f") is None
        assert cells["D4"].find(f"{S}is/{S}t").text == "=CMD|' /C calc'!A0"


def test_create_xlsx_default_keeps_all_formulas_as_inert_text():
    raw = create_xlsx([["Col", "Total"], ["10", "=SUM(A2:A2)"]])
    with ZipFile(BytesIO(raw)) as zf:
        assert b"<f>" not in zf.read("xl/worksheets/sheet1.xml")


def test_create_xlsx_from_markdown_extracts_multiple_named_tables():
    md = (
        "## Vânzări Nord\n\n"
        "| Lună | Suma |\n| --- | --- |\n| Ian | 100 |\n| Total | =SUM(B2:B2) |\n\n"
        "## Vânzări Sud\n\n"
        "| Lună | Suma |\n| --- | --- |\n| Ian | 250 |\n"
    )
    data = create_xlsx_from_markdown(md)
    with ZipFile(BytesIO(data)) as zf:
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_names = [el.attrib["name"] for el in wb.findall(f"{S}sheets/{S}sheet")]
        assert sheet_names == ["Vânzări Nord", "Vânzări Sud"]


def test_xlsx_workbook_rejects_empty_or_excessive_sheets():
    with pytest.raises(ValueError):
        create_xlsx_workbook([])
    with pytest.raises(ValueError):
        create_xlsx_workbook([(f"S{i}", [["a"]]) for i in range(20)])
