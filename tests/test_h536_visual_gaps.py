"""H536: a scanned page and a page that is a picture are named, in documents as scanners and offices make them.

Every case goes through the file_read tool as a model calls it, with the real parsers.
"""
from __future__ import annotations

import pytest

from agents.core.file_tools import FileScope, FileTools, register_file_tools
from agents.core.tool_rpc import ToolRPCServer
from tests.support.document_samples import (
    LOGO,
    PHOTO,
    PROSE,
    Page,
    code,
    notebook,
    pdf,
    pptx,
    scan,
    shown,
    slide,
)


@pytest.fixture
def read(tmp_path):
    server = ToolRPCServer()
    register_file_tools(server, FileTools(FileScope([tmp_path])), enabled=True)

    async def call(name: str, data: bytes, **args) -> dict:
        (tmp_path / name).write_bytes(data)
        answer = await server.handle({"tool": "file_read", "args": {"path": name, **args}})
        assert answer["ok"], answer
        return answer["result"]

    return call


def spans(rows, unit="page"):
    return [(row[f"start_{unit}"], row[f"end_{unit}"]) for row in rows or []]


TEXT = Page(PROSE)
CASES = {
    # name: pages, pages said to have no text, pages said to be mostly a picture, pages with any picture
    "a report of text": ([TEXT] * 4, [], [], []),
    "twelve scanned pages": ([scan()] * 12, [(1, 12)], [(1, 12)], [(1, 12)]),
    "one scanned page in a long report": ([TEXT] * 6 + [scan()] + [TEXT] * 13, [], [(7, 7)], [(7, 7)]),
    "a scan with stamped page numbers": ([scan(f"Received 12.03.2026 - page {n}") for n in range(1, 5)], [], [(1, 4)], [(1, 4)]),
    "a scan with a recognised text layer": ([scan(PROSE * 2, hidden=True)] * 4, [], [], [(1, 4)]),
    "a report with photos on three pages": (
        [TEXT, *[Page(PROSE, [(PHOTO, "direct")])] * 3, TEXT], [], [], [(2, 4)]),
    "a chart that fills a page, with its caption": (
        [TEXT, Page("Figure 3. Load by hour", [((40, 80, 530, 640), "direct")]), TEXT, TEXT, TEXT, TEXT], [], [(2, 2)], [(2, 2)]),
    "a logo on every page": ([Page(PROSE, [(LOGO, "direct")])] * 4, [], [], [(1, 4)]),
    "a short title page with a logo": ([Page("Annual report", [(LOGO, "direct")]), TEXT, TEXT], [], [], [(1, 1)]),
    "pages printed to a file, inside a form": ([TEXT] * 5 + [scan(how="form"), scan("p. 7", how="nested")], [], [(6, 7)], [(6, 7)]),
    "a fax with pictures in its content": ([TEXT] * 5 + [scan(how="inline")], [], [(6, 6)], [(6, 6)]),
    "a fax without resources": ([TEXT] * 5 + [Page("", [((0, 0, 612, 792), "inline")], resources=False)], [], [(6, 6)], [(6, 6)]),
    "a scan stored in strips": ([TEXT] * 5 + [scan("page 6", how="strips")], [], [(6, 6)], [(6, 6)]),
    "letters turned into outlines": ([TEXT] * 5 + [Page(shapes=400)], [], [(6, 6)], []),
    "an empty page with a frame": ([TEXT] * 5 + [Page(shapes=4)], [], [], []),
}


@pytest.mark.parametrize("name", CASES)
async def test_representative_documents_name_the_pages_that_were_not_read(read, name):
    pages, empty, mostly, pictures = CASES[name]
    out = await read("document.pdf", pdf(*pages), max_bytes=2_000_000)
    assert spans(out.get("coverage_warning", {}).get("gaps")) == empty
    visual = out.get("visual_content", {})
    assert spans(visual.get("mostly_image_ranges")) == mostly
    assert spans(visual.get("ranges")) == pictures
    if mostly:
        assert "do not say what the document does not mention" in visual["detail"]
    assert out["content"].count("The committee met") == sum(page.text.count("The committee met") for page in pages)


async def test_a_deck_names_the_slides_that_are_pictures(read):
    out = await read("deck.pptx", pptx(
        slide("Results of the third quarter", PROSE), slide("Our plan", pictures=[0.9]), slide(pictures=[0.3]),
        slide("Orders by region", PROSE, pictures=[0.2]), slide("Load", chart=True), slide()))
    visual = out["visual_content"]
    assert (visual["images"], visual["charts"]) == (3, 1)
    assert spans(visual["ranges"], "slide") == [(2, 5)]
    assert spans(visual["mostly_image_ranges"], "slide") == [(2, 3), (5, 5)]
    assert "## Slide 3\n(no text: this slide holds a picture" in out["content"]
    assert "## Slide 6\n(empty slide)" in out["content"]


async def test_a_notebook_names_the_cells_whose_only_output_is_a_picture(read):
    out = await read("study.ipynb", notebook(
        code("plot(load)", shown(image_png="iVBORw0KGgo=")), code("", shown(image_png="iVBORw0KGgo="))))
    assert spans(out["visual_content"]["mostly_image_ranges"], "cell") == [(2, 2)]
    assert out["visual_content"]["images"] == 2 and "iVBOR" not in str(out)


async def test_a_page_that_draws_itself_and_one_that_draws_millions_of_lines_are_still_read(read, monkeypatch):
    """A form that contains itself, and a plan too large to watch, end in an answer that names the page."""
    looped = pdf(TEXT, scan(how="form")).replace(b"/X0 4 0 R", b"/X0 7 0 R")
    assert looped.index(b"\n7 0 obj") < looped.index(b"/X0 7 0 R") < looped.index(b"\n8 0 obj")
    out = await read("loop.pdf", looped)
    assert "The committee met" in out["content"]
    monkeypatch.setattr("agents.core.local_docs.MAX_WATCHED_PAGE_BYTES", 2000)
    out = await read("plan.pdf", pdf(*[TEXT] * 5, Page(shapes=400)))
    assert spans(out["visual_content"]["mostly_image_ranges"]) == [(6, 6)]


@pytest.mark.parametrize("box", [b"", b"/MediaBox [0 0 612]", b"/MediaBox [/a /b /c /d]", b"/MediaBox [612 792 0 0]"])
async def test_a_pdf_whose_page_size_is_missing_damaged_or_written_backwards_is_read_and_its_scan_named(read, box):
    out = await read("sizes.pdf", pdf(TEXT, scan("p. 2")).replace(b"/MediaBox [0 0 612 792]", box))
    assert out["ok"] is True and "The committee met" in out["content"]
    assert spans(out["visual_content"]["mostly_image_ranges"]) == [(2, 2)]
