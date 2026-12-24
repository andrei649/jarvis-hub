"""Tests for zero-dependency .pptx export, Canvas preview, and Workspace extraction."""
from __future__ import annotations

import base64
import io
import posixpath
import re
import textwrap
import zipfile
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.document_formats import extract_structured_document
from agents.core.office_export import PPTX_MIME, create_pptx, create_pptx_from_markdown, edit_office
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


# ── a three-slide brief, against the documented deck build ───────────────────────────

LONG_BULLET = ("Delivery times fell because the second warehouse opened in March and " * 29).strip()
BRIEF = [
    ("Revenue grew to 1,250 in the third quarter",
     ["Orders rose in every region", "Average order value held at 48"]),
    ("Two warehouses cut delivery to two days", [LONG_BULLET]),
    ("Decide the fourth quarter budget by Friday", ["Approve 300 for the new line", "Name one owner"]),
]
#: What the documented build (finance/pptx-author, python-pptx 1.0.2, ``slide_layouts[1]``) saves
#: for each slide of BRIEF: the layout it uses, then (placeholder idx, type), title first.
DOCUMENTED_LAYOUT = "Title and Content"
DOCUMENTED_PLACEHOLDERS = [("0", "title"), ("1", "obj")]

_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _related(package: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Relationship id → (kind, target part) of *part*."""
    folder, name = posixpath.split(part)
    rels = ElementTree.fromstring(package.read(f"{folder}/_rels/{name}.rels"))
    return {rel.get("Id"): (rel.get("Type").rsplit("/", 1)[1],
                            posixpath.normpath(posixpath.join(folder, rel.get("Target"))))
            for rel in rels}


def _saved_slides(path) -> tuple[tuple[int, int], list[dict]]:
    """The slide size and, in presentation order, each slide's layout name and text boxes."""
    with zipfile.ZipFile(path) as package:
        deck = ElementTree.fromstring(package.read("ppt/presentation.xml"))
        related = _related(package, "ppt/presentation.xml")
        size = deck.find(f"{_P}sldSz")
        slides = []
        for item in deck.iter(f"{_P}sldId"):
            part = related[item.get(f"{_R}id")][1]
            [layout] = [target for kind, target in _related(package, part).values()
                        if kind == "slideLayout"]
            layout_xml = ElementTree.fromstring(package.read(layout))
            boxes = []
            for shape in ElementTree.fromstring(package.read(part)).iter(f"{_P}sp"):
                holder, offset, extent = (shape.find(f".//{tag}") for tag in
                                          (f"{_P}ph", f"{_A}off", f"{_A}ext"))
                fit = shape.find(f"{_P}txBody/{_A}bodyPr/{_A}normAutofit")
                boxes.append({
                    "placeholder": (holder.get("idx", "0"), holder.get("type", "obj")),
                    "box": (int(offset.get("x")), int(offset.get("y")),
                            int(extent.get("cx")), int(extent.get("cy"))),
                    "text": ["".join(node.text or "" for node in paragraph.iter(f"{_A}t"))
                             for paragraph in shape.iter(f"{_A}p")],
                    "points": {int(run.get("sz")) / 100 for run in shape.iter(f"{_A}rPr")},
                    "scale": None if fit is None else int(fit.get("fontScale", "100000")) / 100_000,
                })
            slides.append({"part": part, "raw": package.read(part), "boxes": boxes,
                           "layout": layout_xml.find(f"{_P}cSld").get("name")})
    return (int(size.get("cx")), int(size.get("cy"))), slides


def _fits(shape: dict, scale: float) -> bool:
    """Whether the words, wrapped at half an em a letter, end inside the box at *scale*."""
    [points] = shape["points"]
    size = points * scale
    width, height = shape["box"][2] / 12700 - 50, shape["box"][3] / 12700 - 7.2
    lines = sum(len(textwrap.wrap(text, int(width / (size / 2)))) for text in shape["text"])
    return lines * size * 1.2 <= height


def _assert_layout(size: tuple[int, int], slides: list[dict]) -> None:
    for slide in slides:
        assert slide["layout"] == DOCUMENTED_LAYOUT
        assert [shape["placeholder"] for shape in slide["boxes"]] == DOCUMENTED_PLACEHOLDERS
        for shape in slide["boxes"]:
            x, y, width, height = shape["box"]
            assert min(x, y) >= 0 and min(width, height) > 0
            assert x + width <= size[0] and y + height <= size[1], "the box is on the slide"
            assert shape["scale"] and _fits(shape, shape["scale"]), shape["text"][0][:60]
        title, body = (shape["box"] for shape in slide["boxes"])
        assert title[1] + title[3] <= body[1], "the title ends above the body"


def _texts(slides: list[dict]) -> list[tuple[str, list[str]]]:
    return [(slide["boxes"][0]["text"][0], slide["boxes"][1]["text"]) for slide in slides]


def test_a_three_slide_brief_keeps_its_text_and_layout_after_save_and_after_an_edit(tmp_path):
    client = TestClient(web.app)
    markdown = "\n\n".join(f"## {title}\n" + "\n".join(f"- {bullet}" for bullet in bullets)
                           for title, bullets in BRIEF)
    exported = client.post("/api/canvas/export", json={"format": "pptx", "text": markdown})
    assert exported.status_code == 200
    saved = tmp_path / "brief.pptx"
    saved.write_bytes(exported.content)

    size, slides = _saved_slides(saved)
    assert _texts(slides) == BRIEF
    _assert_layout(size, slides)
    long_body = slides[1]["boxes"][1]
    assert len(LONG_BULLET) > 1900 and not _fits(long_body, 1.0), "20 pt runs past the box"
    assert 0.4 < long_body["scale"] < 1.0
    assert [slides[at]["boxes"][1]["scale"] for at in (0, 2)] == [1.0, 1.0], "short text keeps 20 pt"

    def edit(source, target: str, replacement: str):
        response = client.post("/api/canvas/office-edit", json={
            "kind": "pptx", "source_base64": base64.b64encode(source.read_bytes()).decode(),
            "target": target, "replacement": replacement, "sheet": "Slide 3"})
        assert response.status_code == 200, response.text
        copy = tmp_path / f"copy-{len(list(tmp_path.iterdir()))}.pptx"
        copy.write_bytes(response.content)
        return copy

    longer = edit(saved, "Name one owner", LONG_BULLET)
    size, edited = _saved_slides(longer)
    assert _texts(edited) == [*BRIEF[:2], (BRIEF[2][0], ["Approve 300 for the new line", LONG_BULLET])]
    _assert_layout(size, edited)
    assert edited[2]["boxes"][1]["scale"] < 1.0, "the edited text shrinks to its box"
    assert [slide["raw"] for slide in edited[:2]] == [slide["raw"] for slide in slides[:2]]

    size, back = _saved_slides(edit(longer, LONG_BULLET, "Name one owner"))
    assert _texts(back) == BRIEF
    _assert_layout(size, back)
    assert back[2]["boxes"][1]["scale"] == 1.0, "short text gets its size back"


def test_more_text_than_a_slide_holds_is_kept_whole_at_the_smallest_size(tmp_path):
    saved = tmp_path / "full.pptx"
    saved.write_bytes(create_pptx([{"title": "Full", "bullets": [LONG_BULLET] * 6}]))
    _, [slide] = _saved_slides(saved)
    body = slide["boxes"][1]
    assert body["text"] == [LONG_BULLET] * 6
    assert body["scale"] == 0.4 and not _fits(body, body["scale"])


@pytest.mark.parametrize("before,after", [
    (b"<a:bodyPr><a:normAutofit/></a:bodyPr>", b"<a:bodyPr/>"),
    (b"<a:bodyPr>", b'<a:bodyPr lIns="0">'),
    (b"<a:normAutofit/>", b'<a:normAutofit fontScale="70000" lnSpcReduction="20000"/>'),
    (b"<a:normAutofit/>", b'<a:normAutofit fontScale="77500"/>'),  # measured by another program
    (b' sz="2000"', b""),
    (b'<a:ext cx="10820400" cy="4572000"/>', b'<a:ext cx="wide" cy="4572000"/>'),
])
def test_an_edit_leaves_the_text_fit_of_a_shape_it_cannot_measure(before, after):
    deck = create_pptx([{"title": "Short", "bullets": ["Old text"]}])
    foreign = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(deck)) as source, zipfile.ZipFile(foreign, "w") as target:
        for name in source.namelist():
            raw = source.read(name)
            if name == "ppt/slides/slide1.xml":
                assert before in raw
                raw = raw.replace(before, after)
            target.writestr(name, raw)
    fits = re.compile(rb"<a:bodyPr.*?(?:/>|</a:bodyPr>)")
    edited = edit_office(foreign.getvalue(), "pptx", "Old text", LONG_BULLET)
    with zipfile.ZipFile(foreign) as was, zipfile.ZipFile(io.BytesIO(edited)) as now:
        slide = now.read("ppt/slides/slide1.xml")
        assert LONG_BULLET.encode() in slide
        assert fits.findall(slide) == fits.findall(was.read("ppt/slides/slide1.xml"))
