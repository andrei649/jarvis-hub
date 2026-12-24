"""On Windows, a quantity the OCR engine did not read is marked, never left looking complete.

The pages are the discount and return trial of docs/benchmarks/2026-12-02-workshop-comparison.md:
the cell positions come from its recipe, and the cells taken away are the ones the trial lost.
"""
from __future__ import annotations

import json
import re
import sys

import pytest

from agents.core.workspace import extract
from scripts import ocr_returns_trial as trial
from tests.fixtures.workspace import samples
from tests.fixtures.workspace.doc_helpers import docs_client, upload
from tests.support import workspace_winrt_page
from tests.support.workspace_fixtures import (  # noqa: F401 (ws is a fixture)
    db,
    login,
    seed_company,
    ws,
)

UNREAD = "[quantity not read]"
DISAGREES = "[quantity and amount do not match]"
SCANS = [f"{separator}{dpi}" for separator, dpi in trial.SCANS]


def _font():
    from PIL import ImageFont

    return ImageFont.load_default(size=trial.FONT_SIZE)     # the same on every test machine


def _page(page: int, separator: str, changes: dict | None = None) -> list[dict]:
    """The page as read, column by column like the engine. ``changes`` maps (row, column) to
    another reading, ``None`` when the cell is lost."""
    cells = []
    for number, cell in enumerate(trial.boxes(page, separator, _font())):
        col = number % 5 if cell["row"] >= 0 else 9
        text = (changes or {}).get((cell["row"], col), cell["text"])
        if text is not None:
            cells.append((col, {**cell, "text": text}))
    return [cell for _, cell in sorted(cells, key=lambda pair: pair[0])]


@pytest.fixture
def read(monkeypatch, tmp_path):
    """Pages through the product's Windows engine; one list of cells per attempt at a page."""
    workspace_winrt_page.install(monkeypatch.setattr, tmp_path)

    def pages(*readings) -> list[str]:
        monkeypatch.setenv(workspace_winrt_page.PAGES_ENV, json.dumps(
            [page if isinstance(page[0], list) else [page] for page in readings]))
        engine = extract._ocr_engine()
        return [engine(b"pdf", index, 20) for index in range(len(readings))]

    return pages


def _line(text: str, name: str) -> str:
    [line] = [line for line in text.splitlines() if name in line]
    return line


# What the trial recorded per scan: the first return's quantity on all four, and on the comma
# scans damaged discounts and amounts as well ("4100" for "4,00").
@pytest.mark.parametrize("scan, damage", list(zip(SCANS, (
    {(3, 3): "4100", (2, 3): "2160"}, {(1, 3): None, (2, 4): "43100"}, {(3, 3): None}, {}), strict=True)))
def test_the_unread_return_is_marked_on_all_four_scans_when_every_reading_lacks_it(read, scan, damage):
    separator = scan[0]
    first, second = read(_page(0, separator, {(4, 1): None, **damage}), _page(1, separator))
    figures = " | ".join(("7.00", "0", "-7.00")).replace(".", separator)
    assert _line(first, "Returned binder") == f"| Returned binder | {UNREAD} | {figures} |"
    assert first.count(UNREAD) == 1 and "-1" not in first, "the value is not calculated"
    assert UNREAD not in second and DISAGREES not in second
    assert _line(second, "Returned labels") == "Returned labels -2 3.25 0 -6.50".replace(".", separator)


def test_no_quantity_of_the_trial_can_go_missing_without_a_mark(read):
    for page, (rows, _) in enumerate(trial.PAGES):
        for row in range(1, len(rows) + 1):
            for also in (None, 2, 3):       # alone, or together with the price or the discount
                lost = {(row, 1): None, **({(row, also): None} if also else {})}
                text = read(*[_page(page, ",", lost)] * (page + 1))[page]
                assert UNREAD in _line(text, rows[row - 1][0]), (rows[row - 1], also, text)
                assert text.count(UNREAD) == 1


@pytest.mark.parametrize("heading", ["Quantity", "Cant.", "Oty", None])
def test_a_misread_or_lost_quantity_heading_does_not_hide_the_gap(read, heading):
    [text] = read(_page(0, ".", {(0, 1): heading, (4, 1): None}))
    assert text.count(UNREAD) == 1
    assert re.search(r"Returned binder( \|)? \[quantity not read\]", text), text


@pytest.mark.parametrize("lost, beside", [
    ([(1, 0), (2, 0)], "Returned binder {}"),                    # two descriptions: no aligned table
    ([(0, 1), (3, 0), (3, 3), (3, 4)], "Returned binder {}"),    # the heading, and half of the row above
    ([(2, 0), (4, 0)], "{} 7.00"),                               # its own description
    ([(0, 2), (1, 0), (1, 3), (1, 4)], "Returned binder {}"),    # the headings' row and the first one break off
    ([(0, col) for col in range(5)], "Returned binder {}"),      # every heading
])
def test_a_page_that_loses_more_than_the_return_still_shows_the_gap(read, lost, beside):
    [text] = read(_page(0, ".", {**dict.fromkeys(lost), (4, 1): None}))
    assert beside.format(UNREAD) in re.sub(r"\s*\|\s*", " ", text), text
    assert text.count(UNREAD) == 1


@pytest.mark.parametrize("reading, shown", [
    ("-", f"- {UNREAD}"), ("\u2212", f"\u2212 {UNREAD}"), ("l", f"l {UNREAD}"),
    ("1", f"1 {DISAGREES}"), ("-7", f"-7 {DISAGREES}")])
def test_a_quantity_left_as_a_stroke_or_contradicting_its_amount_is_marked(read, reading, shown):
    [text] = read(_page(0, ".", {(4, 1): reading}))
    assert f"Returned binder {shown} 7.00 0 -7.00" in text
    assert text.count("[") == 1


def test_a_reading_with_every_cell_or_a_recovered_discount_has_no_mark(read):
    for separator in ",.":
        for text in read(_page(0, separator), _page(1, separator)):
            assert "[" not in text and text.count("\n") >= 5


def test_two_smaller_readings_still_repair_a_discount_beside_an_unread_return(read):
    lost = {(4, 1): None}
    [text] = read([_page(0, ",", {(3, 3): "4100", **lost}), _page(0, ",", lost)])
    assert _line(text, "Blue folders") == "| Blue folders | 8 | 4,25 | 4 | 30,00 |"
    assert _line(text, "Returned binder") == f"| Returned binder | {UNREAD} | 7,00 | 0 | -7,00 |"


def _table(*rows: str) -> list[dict]:
    return [{"text": text, "x": 100 + 400 * col, "right": 300 + 400 * col, "y": 200 + 145 * n, "h": 34}
            for n, row in enumerate(rows) for col, text in enumerate(row.split("|")) if text]


INVOICE = ("Item|U.M.|Cant.|Price|Amount|TVA", "Paper|top|4|12,50|50,00|9,50",
           "Toner|buc|3|15,20|45,60|8,66", "Folders|buc|8|4,25|34,00|6,46")


@pytest.mark.parametrize("rows", [
    # a discount in percent; a credit note whose amounts are all negative; amounts with tax added
    ("Item|Qty|Price|Discount|Amount", "Pens|2|10.00|10%|18.00", "Pads|3|3.33|5|9.49", "Tape|1|4.00|0|4.00"),
    ("Item|Qty|Price|Amount", "Pens|2|1.50|-3.00", "Pads|3|2.00|-6.00", "Tape|1|4.00|-4.00"),
    ("Item|Qty|Price|Amount", "Pens|2|10.00|23.80", "Pads|3|2.00|7.14", "Tape|1|4.00|4.76"),
    # a voucher with a negative price; a half unit; thousands; a total row inside the grid
    ("Item|Qty|Price|Amount", "Pens|2|1.50|3.00", "Pads|1,5|2.00|3.00", "Voucher|1|-2.00|-2.00"),
    ("Item|Qty|Price|Amount", "Desk|10|1.250,00|12.500,00", "Pads|3|2,00|6,00", "Tape|1|4,00|4,00"),
    ("Item|Qty|Price|Amount", "Pens|2|1.50|3.00", "Pads|3|2.00|6.00", "Total||3.50|9.00"),
    # no quantity column at all, also with whole numbers before a price
    ("City|2024|2025|Change", "Cluj|12|14|2", "Iasi|9||1", "Arad|7|8|1"),
    ("Pizza|Small|Large|Family", "Plain|12|14.50|20.00", "Ham||11.00|15.00", "Tuna|7|8.00|11.00"),
    # totals as Romanian invoices print them, over the value and the tax column, then the tax summary
    *[(*INVOICE, f"{label}||||129,60|24,62") for label in (
        "Total", "TOTAL:", "Total factur\u0103", "Total (RON)", "Total f\u0103r\u0103 TVA", "TVA 19%", "Suma", "Net total")],
    (*INVOICE, "Cota TVA||||Baza|TVA", "19%||||129,60|24,62", "9%||||50,00|4,50"),
    # the headings were lost, and the first row starts with the unit "buc", which is also a heading
    ("Folders|buc|4|12,50|50,00", "Oil|kg|3|15,20|45,60", "Milk|l|8|4,25|34,00", "Pens|buc|1|7,00|7,00"),
])
def test_ordinary_tables_are_not_accused(read, rows):
    [text] = read(_table(*rows))
    assert "[" not in text and len(text.splitlines()) == len(rows), text


@pytest.mark.parametrize("below", [
    ("Note|sent", "Total||||129,60|24,62"), ("Subtotal|||||129,60", "Total RON||||129,60|24,62"),
    ("Note|sent", "19%||||129,60|24,62"), ("Thank you", "Due||||30|2026", "Phone||||0722|123456")])
def test_what_stands_below_the_table_is_not_accused(read, below):
    [text] = read(_table(*INVOICE, *below))
    assert "[" not in text, text


@pytest.mark.parametrize("rows", [
    ("Item|U.M.|Cant.|Price|Amount", "|top|4|12,50|50,00", "|box|3|15,20|45,60", "|buc|8|4,25|34,00"),
    ("Folders|buc|4|12,50|50,00", "Oil|kg|3|15,20|45,60", "Milk|l|8|4,25|34,00")])
def test_the_unit_buc_is_not_taken_for_the_quantity_heading(read, rows):
    [text] = read(_table(*rows, "Return|buc||7,00|-7,00"))
    assert re.search(r"Return( \|)?\s+buc( \|)? \[quantity not read\]", text), text
    assert text.count("[") == 1


def test_the_tesseract_reading_is_left_as_it_was():
    cells = _page(0, ".", {(4, 1): None})
    boxes = "\n".join(
        f"5\t1\t1\t{n}\t1\t{i}\t{int(c['x'] + 24 * c['text'].find(word))}\t{int(c['y'])}\t{22 * len(word)}"
        f"\t{int(c['h'])}\t95\t{word}" for n, c in enumerate(cells) for i, word in enumerate(c["text"].split()))
    text = extract._invoice_rows(" ".join(c["text"] for c in cells), boxes, boxes, boxes)
    assert "| Returned binder | | 7.00 | 0 | -7.00 |" in text.splitlines()


def test_the_mark_reaches_the_index_and_the_original_stays_open_after_an_upload(ws, monkeypatch):  # noqa: F811
    from agents.core.workspace import extract_process, retrieval

    monkeypatch.setattr(extract_process, "_owned_command", lambda: [sys.executable, "-c", (
        "import sys; from tests.support import workspace_winrt_page; workspace_winrt_page.install(); "
        "from agents.core.workspace.extract_process import _worker; _worker()")])
    monkeypatch.setenv("NERVA_WORKSPACE_KILLABLE_EXTRACTION", "1")
    monkeypatch.setenv("NERVA_WORKSPACE_OCR", "1")
    monkeypatch.setenv(workspace_winrt_page.PAGES_ENV, json.dumps(
        [[_page(0, ",", {(4, 1): None})], [_page(1, ",")]]))
    conn = db()
    try:
        company = seed_company(conn)
        client = docs_client()
        csrf = login(client, company.member_a.email)
        document = upload(client, csrf, company.dept_a, "retur.pdf", samples.build_blank_pdf(2)).json()
        assert (document["status"], document["ocr"]) == ("ready", True), document
        hits = retrieval.search(conn, department_ids=[company.dept_a], include_company=False,
                                query="Returned binder")
        assert hits[0].page == 1
        assert f"| Returned binder | {UNREAD} | 7,00 | 0 | -7,00 |" in hits[0].text.splitlines()
        assert client.get(f"/api/workspace/documents/{document['id']}/file").status_code == 200
    finally:
        conn.close()


def test_the_trial_can_be_drawn_again_and_scored_with_todays_code(read, monkeypatch, tmp_path, capsys):
    from io import BytesIO

    from pypdf import PdfReader

    from agents.core.workspace import ocr_check

    monkeypatch.setattr(trial, "_font", lambda: (_font(), "test"))
    lost = {(4, 1): None}

    async def extract_document(data, kind):
        pages = PdfReader(BytesIO(data)).pages
        assert kind == "pdf" and [page.extract_text() for page in pages] == ["", ""]
        # Each file is the next scan of the trial.
        separator = trial.SCANS[len(seen)][0]
        seen.append(data)
        texts = read(_page(0, separator, lost), _page(1, separator))
        return extract.Extracted(tuple(extract.Segment(n, plain(t)) for n, t in enumerate(texts, 1)), 2, ("ocr",))

    def run() -> tuple[int, str]:
        seen.clear()
        code = trial.main(["--out", str(tmp_path / "trial"), "--score"])
        return code, capsys.readouterr().out

    seen: list[bytes] = []
    plain = str
    monkeypatch.setattr(extract, "extract_document", extract_document)
    code, out = run()
    assert code == 0 and "exact rows: 28/32" in out
    assert "rows whose quantity is marked: 4" in out and "no mark: 0" in out
    # The same reading without its marks is what the score calls silent.
    plain = lambda text: text.replace(UNREAD, "")  # noqa: E731
    code, out = run()
    assert code == 1 and "no mark: 4" in out
    assert "returns-comma-110dpi.pdf: page 1, Returned binder | -1 | 7,00 | 0 | -7,00: SILENT" in out
    assert len(set(seen)) == 4
    # A mark is not a word of the page: ocr-check still counts a row whose figures were all read.
    assert ocr_check.unmatched([(1, ocr_check._words("Desk | 2 | 7.00 | 15.00"))],
                               f"Desk 2 {DISAGREES} 7.00 15.00") == []
    # The row file is the one ``ocr-check --expect`` reads.
    assert len(ocr_check.read_expected(str(tmp_path / "trial" / "returns-comma-110dpi.txt"))) == 8
