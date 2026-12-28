"""H576: what an agent reads with file_read is what the owner sees of the same file in the app, page by page.

The tool runs over ToolRPC as a model calls it; the app is the route behind **Attach → Files** (what the page makes of
its answer is in frontend/src/test/composer-documents.test.tsx).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.document_reading import ENDINGS, notes
from agents.core.file_tools import FILE_TOOL_SPECS, FileScope, FileTools, register_file_tools
from agents.core.tool_rpc import ToolRPCServer
from tests.fixtures.workspace import samples
from tests.support import document_samples as docs

NOTEBOOK = docs.notebook(
    {"cell_type": "markdown", "source": "# Load by hour\n\n| hour | load |\n| --- | --- |\n| 8 | 41.5 |"},
    docs.code("load.max()", {"output_type": "execute_result", "data": {"text/plain": ["41", ".5"], "text/html": "<b>41.5</b>"}}),
    docs.code("plot(load)", docs.shown(image_png="iVBORw0KGgo=")),
    docs.code("1/0", {"output_type": "error", "ename": "ZeroDivisionError", "evalue": "division by zero"}))
TABLES = docs.changed(samples.build_xlsx({
    "Costs": [["Part", None, "Paid on", "Share", "Ok"], ["Roof | tiles", None, ("date", 46113), ("pct", 0.25), True]],
    "Sums": [["Total"], [12.5]], "Empty": []}), {"xl/worksheets/sheet2.xml": (
        f'<worksheet xmlns="{samples.S_NS}"><sheetData><row r="1"><c r="A1"><f>SUM(B1:B9)</f><v>12.5</v></c></row></sheetData></worksheet>')})
REPORT = docs.pdf(docs.Page("Page one. " + docs.PROSE), "Page two.", docs.scan("p. 3"), docs.scan(), "Page five.")


@pytest.fixture(scope="module")
def app():
    return TestClient(web.app)


@pytest.fixture
def both(app, tmp_path):
    """The answers of the tool and of the app about one file."""
    server = ToolRPCServer()
    register_file_tools(server, FileTools(FileScope([tmp_path])), enabled=True)

    async def ask(name, data, **args):
        (tmp_path / name).write_bytes(data)
        tool = await server.handle({"tool": "file_read", "args": {"path": name, **args}})
        seen = app.post("/api/canvas/office-preview", params={"kind": name.rpartition(".")[2], **args}, content=data,
                        headers={"Content-Type": "application/octet-stream"})
        return tool.get("result") or tool, seen

    return ask


def words(seen, separator="\n") -> str:
    assert seen.status_code == 200, seen.text
    assert not any(part["truncated"] for part in seen.json()["segments"])
    return separator.join(part["text"] for part in seen.json()["segments"] if part["text"] or separator == "\n")


@pytest.mark.parametrize(("name", "data", "unit", "labels", "holds"), [
    ("study.ipynb", NOTEBOOK, "cell", ["Cell 1", "Cell 2", "Cell 3", "Cell 4"],
     ["| 8 | 41.5 |", "```python\nload.max()\n```\n\nOutput:\n41.5", "ZeroDivisionError: division by zero"]),
    ("costs.xlsx", TABLES, "sheet", ["Costs", "Sums", "Empty"],
     ["| Part |  | Paid on | Share | Ok |", "| Roof \\| tiles |  | 2026-04-01 | 25% | TRUE |", "| 12.5 |", "(empty sheet)"]),
    ("report.pdf", REPORT, "page", [f"Page {n}" for n in range(1, 6)], ["Page one. The committee met", "Page five."]),
    ("plan.pptx", docs.pptx(docs.slide("Plan", "Repair the roof"), docs.slide(pictures=[0.9])), "slide",
     ["Slide 1: Plan", "Slide 2"], ["Repair the roof", "(no text: this slide holds a picture"]),
    ("letter.rtf", b"{\\rtf1 Dear all,\\par the offer is late.}", None, ["Document"], ["Dear all,\nthe offer is late."]),
    ("contract.docx", samples.build_docx(), None, ["Document"], ["| Furnizor | Termen de plată |"]),
])
async def test_notebooks_tables_pages_and_texts_read_the_same_in_the_tool_and_in_the_app(both, name, data, unit, labels, holds):
    tool, seen = await both(name, data)
    assert words(seen, "\n\n" if unit == "cell" else "\n") == tool["content"]
    assert all(text in tool["content"] for text in holds)
    assert "iVBOR" not in seen.text + str(tool)
    shown = seen.json()
    assert [part["label"] for part in shown["segments"]] == labels
    assert shown.get("notes", []) == notes(tool)
    if unit is None:
        assert "pages" not in shown and "pages" not in tool
    else:
        assert shown["pages"] == {"unit": unit, "total": len(labels)}
        assert (tool["pages"]["unit"], tool["pages"]["total"], tool["pages"]["from"], tool["pages"]["to"]) == (
            unit, len(labels), 1, len(labels))


@pytest.mark.parametrize(("name", "data"), [("study.ipynb", NOTEBOOK), ("costs.xlsx", TABLES), ("report.pdf", REPORT)])
async def test_a_range_gives_exactly_those_parts_in_both(both, name, data):
    whole, _seen = await both(name, data)
    total = whole["pages"]["total"]
    for asked, first, last in (("2", 2, 2), ("2-3", 2, 3), ("2-", 2, total), ("1-99", 1, total), (" 3 - 3 ", 3, 3)):
        tool, seen = await both(name, data, pages=asked)
        assert (tool["pages"]["from"], tool["pages"]["to"], tool["pages"]["total"]) == (first, last, total)
        assert [part["number"] for part in seen.json()["segments"]] == list(range(first, last + 1))
        assert words(seen, "\n\n" if name.endswith("ipynb") else "\n") == tool["content"], asked
        assert tool["content"] in whole["content"] and tool["cached"] is True
        assert tool["text_size"] == len(tool["content"].encode()) and tool["truncated"] is False
    assert whole["content"] != tool["content"]


async def test_a_page_without_text_is_named_in_the_range_that_was_asked_for(both):
    tool, _seen = await both("report.pdf", REPORT, pages="3-4")
    assert tool["content"] == "p. 3\n" and tool["pages"]["without_text"] == "4"
    tool, seen = await both("report.pdf", REPORT, pages="4")
    assert tool["content"] == "" and tool["ok"] is True
    assert tool["pages"] == {"unit": "page", "total": 5, "from": 4, "to": 4, "without_text": "4"}
    assert seen.json()["segments"][0] == {"label": "Page 4", "text": "", "truncated": False, "offset": 0,
                                          "total_characters": 0, "number": 4}


async def test_offsets_and_lines_count_inside_the_range_and_reach_its_end(both):
    pages = [f"Page {n} " + "word " * 60 for n in range(1, 8)]
    data = docs.pdf(*pages)
    text, offset, spans = "", 0, []
    while offset is not None:
        tool, _seen = await both("long.pdf", data, pages="3-5", offset=offset, max_bytes=250)
        text, offset = text + tool["content"], tool.get("next_offset")
        spans.append((tool["pages"]["from"], tool["pages"]["to"]))
    whole, _seen = await both("long.pdf", data, pages="3-5")
    assert text == whole["content"] and "Page 3 " in text and "Page 5 " in text and "Page 6 " not in text
    assert spans[0] == (3, 3) and spans[-1] == (5, 5)
    lines, _seen = await both("long.pdf", data, pages="4", line_limit=1)
    alone, _seen = await both("long.pdf", data, pages="4")
    assert lines["content"] == alone["content"].splitlines(keepends=True)[0] and lines["content"].startswith("Page 4 ")
    assert lines["total_lines"] == len(alone["content"].splitlines()) and lines["next_line_offset"] == 2


async def test_a_range_that_is_not_there_is_refused_with_how_many_parts_there_are(both):
    tool, seen = await both("report.pdf", REPORT, pages="6-9")
    assert (tool["ok"], tool["reason"], tool["pages"]) == (False, "pages_out_of_range", {"unit": "page", "total": 5})
    assert tool["detail"] == "this document has 5 pages"
    assert seen.status_code == 422 and seen.json()["detail"] == "This document has 5 pages."
    for asked in ("7-3", "0", "-2", "two", "1,3", "", "1-2-3", "١"):
        tool, seen = await both("report.pdf", REPORT, pages=asked)
        assert tool["ok"] is False and tool["reason"] == "bad_pages" and seen.status_code == 422, asked
        assert "such as 3, 3-7 or 3-" in seen.json()["detail"]
    tool, seen = await both("contract.docx", samples.build_docx(), pages="1")
    assert tool["reason"] == "no_pages" and "line_offset" in tool["detail"]
    assert seen.status_code == 422 and "no numbered pages" in seen.json()["detail"]
    tool, _seen = await both("plain.txt", b"text", pages="1")
    assert tool["reason"] == "no_pages"


OLD = "which Nerva does not read: open it in the program that made it and save it as"


@pytest.mark.parametrize(("name", "data", "says"), [
    ("minutes.doc", docs.old_office("WordDocument"), f"this is a Word file of the old format, {OLD} .docx"),
    ("stock.xls", docs.old_office("Workbook"), f"this is an Excel file of the old format, {OLD} .xlsx"),
    ("show.ppt", docs.old_office("PowerPoint Document"), f"this is a PowerPoint file of the old format, {OLD} .pptx"),
    ("tool.xlsm", docs.changed(samples.build_xlsx(), {"xl/vbaProject.bin": b"\x00"}), f"this is an Excel file with macros, {OLD} .xlsx"),
    ("deck.numbers", docs.zipped({"Index/Document.iwa": b"\x00"}), f"this is an Apple Numbers file, {OLD} .xlsx"),
    ("locked.xlsx", docs.locked_office(), "this file is protected with a password"),
    ("locked.pdf", samples.build_encrypted_pdf(), "the file is protected with a password: save a copy without it"),
])
async def test_an_old_or_locked_format_is_refused_with_the_same_words(both, name, data, says):
    tool, seen = await both(name, data)
    assert tool["ok"] is False and tool["detail"].startswith(says)
    assert seen.status_code == 422 and seen.json()["detail"].lower().startswith(says.lower())


async def test_the_tool_names_every_format_that_it_reads_and_the_app_takes_the_same(both):
    described = FILE_TOOL_SPECS["file_read"]["description"]
    for ending in ENDINGS:
        assert ending in described or ending[1:].upper() in described, ending
    for ending in (".doc", ".xls", ".ppt"):
        assert ending in described
    assert set(web.app.openapi()["paths"]["/api/canvas/office-preview"]["post"]["parameters"][0]["schema"]["enum"]) == {
        ending[1:] for ending in ENDINGS}


async def test_a_long_sheet_and_a_long_document_can_be_read_to_the_end_in_the_app(app):
    def look(kind, data, **params):
        return app.post("/api/canvas/office-preview", params={"kind": kind, **params}, content=data,
                        headers={"Content-Type": "application/octet-stream"})

    sheet = samples.build_xlsx({"Short": [["a"]], "Long": [[f"row {n}", "x" * 40] for n in range(500)]})
    long = look("xlsx", sheet).json()["segments"][1]
    text = long["text"]
    assert long["truncated"] and long["total_characters"] > 12_000
    while long["truncated"]:
        long = look("xlsx", sheet, pages=str(long["number"]), offset=long["offset"] + 12_000).json()["segments"][0]
        text += long["text"]
    assert text.count("| row ") == 500 and len(text) == long["total_characters"]
    assert look("xlsx", sheet, offset=12_000).status_code == 422            # which sheet?
    assert look("xlsx", sheet, pages="1", offset=12_000).status_code == 422
    book = docs.pdf(*[f"Page {n}." for n in range(1, 71)])
    first = look("pdf", book).json()
    assert len(first["segments"]) == 32 and first["pages"]["total"] == first["total_segments"] == 70
    assert [part["text"] for part in look("pdf", book, pages="69-").json()["segments"]] == ["Page 69.", "Page 70."]


async def test_a_deck_with_a_very_long_title_has_a_label_that_the_page_takes(both):
    """The page refuses a whole answer with a label of more than 200 characters or with a tab in it."""
    _tool, seen = await both("long.pptx", docs.pptx(docs.slide("Why\tnot " * 40, "Body")))
    [part] = seen.json()["segments"]
    assert part["label"].startswith("Slide 1: Why not Why not") and len(part["label"]) == 200 and "Body" in part["text"]


async def test_an_office_file_under_an_old_name_is_read_and_still_held_to_the_limits_of_the_app(both, monkeypatch):
    from agents.core.workspace import extract

    tool, seen = await both("old-name.doc", samples.build_docx())
    assert words(seen) == tool["content"] and tool["format"] == "docx"
    asked = []

    async def refuse(_data, kind, **_more):
        asked.append(kind)
        raise extract.ExtractionError("too_much_text", "a bomb")

    monkeypatch.setattr(extract, "extract_document", refuse)
    for name, data in (("old-name.doc", samples.build_docx()), ("old-name.xls", samples.build_xlsx()), ("a.docx", samples.build_docx())):
        _tool, seen = await both(name, data)
        assert seen.status_code == 413
    assert asked == ["docx", "xlsx", "docx"]


async def test_the_app_reads_a_pdf_first_where_it_can_be_killed_when_the_owner_set_that(app, monkeypatch):
    from agents.core.workspace import extract

    async def refuse(data, kind, **_more):
        raise extract.ExtractionError("timeout", "killed")

    def look():
        return app.post("/api/canvas/office-preview", params={"kind": "pdf"}, content=REPORT,
                        headers={"Content-Type": "application/octet-stream"}).status_code

    monkeypatch.setattr(extract, "extract_document", refuse)
    assert look() == 200
    monkeypatch.setenv("NERVA_WORKSPACE_KILLABLE_EXTRACTION", "1")
    assert look() == 503
