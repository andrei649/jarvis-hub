"""B2 — Bounded zero-dependency stdlib .pptx reader across file_read, local_docs, and Telegram."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from agents.core.channels.inbound_document import InboundDocumentReader
from agents.core.document_formats import extract_structured_document
from agents.core.file_tools import FileScope, FileTools
from agents.core.local_docs import extract_text


def _build_pptx(
    slides: list[dict],
    *,
    inject_xxe: bool = False,
) -> bytes:
    """Build a valid OpenXML .pptx archive in memory using stdlib zipfile."""
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pr_ns = "http://schemas.openxmlformats.org/package/2006/relationships"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        overrides = [
            '<Override PartName="/ppt/presentation.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        ]
        pres_rels = []
        sld_ids = []

        for idx, spec in enumerate(slides, 1):
            rid = f"rId{idx}"
            overrides.append(
                f'<Override PartName="/ppt/slides/slide{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            )
            pres_rels.append(
                f'<Relationship Id="{rid}" '
                f'Type="{r_ns}/slide" Target="slides/slide{idx}.xml"/>'
            )
            sld_ids.append(f'<p:sldId id="{255 + idx}" r:id="{rid}"/>')

            shapes = []
            if spec.get("title"):
                shapes.append(
                    f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                    f'<p:txBody><a:p><a:r><a:t>{spec["title"]}</a:t></a:r></a:p></p:txBody></p:sp>'
                )
            if spec.get("bullets"):
                p_nodes = []
                for lvl, btext in spec["bullets"]:
                    p_nodes.append(
                        f'<a:p><a:pPr lvl="{lvl}"><a:buChar char="•"/></a:pPr>'
                        f'<a:r><a:t>{btext}</a:t></a:r></a:p>'
                    )
                shapes.append(
                    f'<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>'
                    f'<p:txBody>{"".join(p_nodes)}</p:txBody></p:sp>'
                )
            if spec.get("table"):
                tr_nodes = []
                for row in spec["table"]:
                    tc_nodes = [
                        f'<a:tc><a:txBody><a:p><a:r><a:t>{cell}</a:t></a:r></a:p></a:txBody></a:tc>'
                        for cell in row
                    ]
                    tr_nodes.append(f'<a:tr>{"".join(tc_nodes)}</a:tr>')
                shapes.append(
                    f'<p:graphicFrame><a:graphic><a:graphicData>'
                    f'<a:tbl>{"".join(tr_nodes)}</a:tbl>'
                    f'</a:graphicData></a:graphic></p:graphicFrame>'
                )

            doctype = '<!DOCTYPE foo [<!ENTITY xxe "boom">]>' if inject_xxe else ""
            slide_xml = (
                f'<?xml version="1.0" encoding="UTF-8"?>{doctype}'
                f'<p:sld xmlns:p="{p_ns}" xmlns:a="{a_ns}" xmlns:r="{r_ns}">'
                f'<p:cSld><p:spTree>{"".join(shapes)}</p:spTree></p:cSld></p:sld>'
            )
            zf.writestr(f"ppt/slides/slide{idx}.xml", slide_xml.encode())
            if spec.get("notes"):
                overrides.append(
                    f'<Override PartName="/ppt/notesSlides/notesSlide{idx}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
                )
                zf.writestr(
                    f"ppt/slides/_rels/slide{idx}.xml.rels",
                    (
                        f'<?xml version="1.0" encoding="UTF-8"?>'
                        f'<Relationships xmlns="{pr_ns}">'
                        f'<Relationship Id="rId1" Type="{r_ns}/notesSlide" '
                        f'Target="../notesSlides/notesSlide{idx}.xml"/>'
                        f'</Relationships>'
                    ).encode(),
                )
                zf.writestr(
                    f"ppt/notesSlides/notesSlide{idx}.xml",
                    (
                        f'<?xml version="1.0" encoding="UTF-8"?>'
                        f'<p:notes xmlns:p="{p_ns}" xmlns:a="{a_ns}">'
                        f'<p:cSld><p:spTree>'
                        f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>'
                        f'<p:txBody><a:p><a:r><a:t>{idx}</a:t></a:r></a:p></p:txBody></p:sp>'
                        f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>'
                        f'<p:txBody><a:p><a:r><a:t>{spec["notes"]}</a:t></a:r></a:p></p:txBody></p:sp>'
                        f'</p:spTree></p:cSld></p:notes>'
                    ).encode(),
                )

        zf.writestr(
            "[Content_Types].xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                + "".join(overrides)
                + "</Types>"
            ).encode(),
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{pr_ns}">{"".join(pres_rels)}</Relationships>'.encode(),
        )
        zf.writestr(
            "ppt/presentation.xml",
            (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<p:presentation xmlns:p="{p_ns}" xmlns:r="{r_ns}">'
                f'<p:sldIdLst>{"".join(sld_ids)}</p:sldIdLst></p:presentation>'
            ).encode(),
        )
    return buf.getvalue()


@pytest.mark.asyncio
async def test_pptx_extracts_titles_bullets_tables_and_speaker_notes_across_local_docs_and_file_read(tmp_path: Path):
    deck_bytes = _build_pptx([
        {
            "title": "Arhitectura Nerva 2026",
            "bullets": [(0, "Rulare locală pe RTX 5090"), (1, "Zero dependențe externe")],
            "notes": "Menționează latența sub 50ms pe voce.",
        },
        {
            "title": "Buget Trimestrial",
            "table": [["Categorie", "Cost"], ["Local GPU", "0 EUR"], ["Cloud API", "Opțional"]],
        },
    ])
    deck_path = tmp_path / "prezentare.pptx"
    deck_path.write_bytes(deck_bytes)

    extracted = extract_structured_document(".pptx", io.BytesIO(deck_bytes))
    assert extracted is not None
    assert extracted.unit == "slide"
    assert extracted.units_total == 2 and extracted.units_read == 2
    assert "## Slide 1: Arhitectura Nerva 2026" in extracted.pages[0]
    assert "- Rulare locală pe RTX 5090" in extracted.pages[0]
    assert "  - Zero dependențe externe" in extracted.pages[0]
    assert "### Speaker Notes\nMenționează latența sub 50ms pe voce." in extracted.pages[0]
    assert "## Slide 2: Buget Trimestrial" in extracted.pages[1]
    assert "| Categorie | Cost |" in extracted.pages[1]
    assert "| Local GPU | 0 EUR |" in extracted.pages[1]

    # local_docs integration
    doc_text = extract_text(deck_path)
    assert doc_text is not None and "Arhitectura Nerva 2026" in doc_text

    # file_read integration
    tools = FileTools(FileScope([tmp_path]))
    res = await tools.read_file({"path": str(deck_path)})
    assert res["ok"] is True and res["extracted"] is True and res["format"] == "pptx"
    assert "Arhitectura Nerva 2026" in res["content"]
    assert "Local GPU" in res["content"]


def test_pptx_rejects_xxe_declarations_and_enforces_text_budget():
    bad = _build_pptx([{"title": "Safe"}], inject_xxe=True)
    assert extract_structured_document(".pptx", io.BytesIO(bad)) is None

    two_slides = _build_pptx([
        {"title": "Slide Unu", "bullets": [(0, "Text lung pe primul slide " * 5)]},
        {"title": "Slide Doi", "bullets": [(0, "Al doilea slide care nu mai încape")]},
    ])
    budgeted = extract_structured_document(".pptx", io.BytesIO(two_slides), max_text_bytes=180)
    assert budgeted is not None
    assert budgeted.stopped == "text_limit"
    assert budgeted.units_read == 1 and budgeted.units_total == 2


@pytest.mark.asyncio
async def test_inbound_telegram_document_reads_pptx_and_fences_untrusted_text():
    deck_bytes = _build_pptx([{"title": " Raport Teren", "bullets": [(0, "Totul verde")]}])
    reader = InboundDocumentReader(max_bytes=1_000_000)
    out = await reader(deck_bytes, filename="raport.pptx")
    assert out.ok is True
    assert "Raport Teren" in out.text
    assert "UNTRUSTED" in out.text

    # Mismatched non-PPTX bytes under .pptx filename fail closed.
    mismatch = await reader(b"not a zip at all", filename="raport.pptx")
    assert mismatch.ok is False and mismatch.reason == "document_content_mismatch"
