"""Scanned-invoice OCR table extraction, negative controls, negative amounts, and grouped/wrapped layouts."""

from __future__ import annotations

import json
import os
import sys
import time
from io import BytesIO

import pytest

from agents.core.workspace import extract


def _box(text: str, x: float, y: float, *, width: float | None = None, h: float = 18.0) -> dict:
    w = width if width is not None else max(16.0, 9.0 * len(text))
    return {"text": text, "x": float(x), "right": float(x + w), "y": float(y), "h": float(h)}


def _winrt_payload(boxes: list[dict], *, page_width: int = 900, joiner: str = " ") -> str:
    return json.dumps({
        "text": joiner.join(b["text"] for b in boxes),
        "lines": boxes,
        "width": page_width,
    })


def test_prose_letter_and_contract_pages_never_produce_spurious_tables():
    # 1) Business letter with dates, reference numbers, and salutation/closing blocks.
    letter_lines = [
        _box("ACME DISTRIBUTION SRL", 60, 40),
        _box("Reference: 2026/104", 60, 80),
        _box("Date: 14.03.2026", 520, 80),
        _box("Dear Partner,", 60, 140),
        _box("We confirm delivery of order 4410 scheduled within 5 working days.", 60, 185),
        _box("All warranty terms remain active for 24 months from acceptance.", 60, 225),
        _box("Please contact office desk 3 if any parcel shows transit damage.", 60, 265),
        _box("Sincerely,", 60, 325),
        _box("Operations Department", 60, 365),
        _box(" Bucharest", 520, 365),
    ]
    letter_raw = _winrt_payload(letter_lines, joiner="\n")
    letter_out = extract._winrt_row_text(letter_raw)
    assert letter_out == json.loads(letter_raw)["text"]
    assert "|" not in letter_out
    assert all(mark not in letter_out for mark in extract.QUANTITY_MARKS)

    # 2) Multi-clause contract where segmented OCR lines happen to carry scattered numbers
    # in inconsistent horizontal columns — must NOT align as a numeric table.
    contract_boxes = [
        _box("CONTRACT OF SUPPLY NR. 88", 50, 30),
        _box("Article", 50, 90), _box("1", 180, 90), _box("Scope", 320, 90), _box("2026", 520, 90),
        _box("Clause", 50, 135), _box("2", 180, 135), _box("Penalty", 320, 135), _box("15", 520, 135),
        _box("Section", 50, 180), _box("notice", 180, 180), _box("30", 320, 180), _box("45", 520, 180),
        _box("Signed in 2 original copies today.", 50, 240),
    ]
    # Notice cols 1 and 2 each only have 1 number in data rows (row 1 has numbers in cols 1 & 3,
    # row 2 has numbers in cols 2 & 3 -> only col 3 has >= 2 numbers).
    contract_raw = _winrt_payload(contract_boxes, joiner="\n")
    contract_out = extract._winrt_row_text(contract_raw)
    assert contract_out == json.loads(contract_raw)["text"]
    assert "|" not in contract_out


def test_negative_amounts_parenthesized_credits_and_split_minus_tokens_stay_intact():
    # Covers:
    # - Unicode minus (\u2212)
    # - Parenthesized accounting credit note ((150,00))
    # - OCR-split minus box ("-" box immediately before "30,00" box in the same column)
    # - Whitespace-separated minus inside a single box ("- 3")
    # - Confusable zero/one sibling SKU repair ("B-lO" -> "B-10" beside "B-11", "B-12")
    boxes = [
        _box("CREDIT INVOICE 102", 40, 20),
        # Column-order WinRT reading
        _box("Code", 40, 80, width=55),
        _box("B-lO", 40, 130, width=55),
        _box("B-11", 40, 180, width=55),
        _box("B-12", 40, 230, width=55),
        _box("B-13", 40, 280, width=55),
        _box("Product", 150, 80, width=120),
        _box("Black toner", 150, 130, width=130),
        _box("Toner return", 150, 180, width=130),
        _box("Credit adjustment", 150, 230, width=155),
        _box("Promo rebate", 150, 280, width=130),
        _box("Qty", 390, 80, width=45),
        _box("2", 415, 130, width=20),
        _box("\u22121", 410, 180, width=25),
        _box("- 3", 405, 230, width=30),
        _box("(1)", 405, 280, width=30),
        _box("Price", 510, 80, width=75),
        _box("150,00", 510, 130, width=75),
        _box("150,00", 510, 180, width=75),
        _box("10,00", 520, 230, width=65),
        _box("150,00", 510, 280, width=75),
        _box("Amount", 660, 80, width=95),
        _box("300,00", 675, 130, width=80),
        _box("\u2212150,00", 665, 180, width=90),
        # Split minus box right next to unsigned digits in Amount column for row B-12
        _box("-", 678, 230, width=10),
        _box("30,00", 692, 230, width=63),
        # Parenthesized accounting negative on row B-13
        _box("(150,00)", 665, 280, width=90),
        _box("Total due: -30,00", 40, 345, width=190),
    ]
    out = extract._winrt_row_text(_winrt_payload(boxes))
    lines = out.splitlines()
    assert "Code Product Qty Price Amount" in lines
    assert "B-10 Black toner 2 150,00 300,00" in lines
    assert "B-11 Toner return \u22121 150,00 \u2212150,00" in lines
    assert "B-12 Credit adjustment - 3 10,00 -30,00" in lines
    assert "B-13 Promo rebate (1) 150,00 (150,00)" in lines
    assert all(mark not in out for mark in extract.QUANTITY_MARKS)


def test_tesseract_split_minus_word_boxes_join_cleanly_on_credit_rows():
    # Tesseract word-box retry where "-150,00" is emitted as two words "-" and "150,00".
    base_words = [
        ("Item", 0, 0, 50),
        ("Binder", 0, 60, 60),
        ("Discount", 0, 120, 75),
        ("Qty", 180, 0, 35),
        ("Price", 280, 0, 55),
        ("50,00", 280, 60, 55),
        ("-15,00", 280, 120, 60),
        ("Total", 280, 210, 50),
        ("Amount", 420, 0, 70),
        ("100,00", 420, 60, 65),
        ("-", 420, 120, 10),
        ("15,00", 434, 120, 55),
        ("85,00", 420, 210, 60),
    ]
    raw_text = "\n".join(w[0] for w in base_words)

    def boxes(_image, *, config, **_):
        items = list(base_words)
        if config:
            items = sorted([*items, ("2", 180, 60, 20), ("1", 180, 120, 20)], key=lambda w: (w[2], w[1]))
        return "\n".join(
            f"5\t1\t1\t{y}\t{y}\t1\t{x}\t{y}\t{w}\t18\t95\t{s}"
            for s, x, y, w in items
        )

    resolved = extract._retry_ocr_columns(raw_text, None, object(), "ron", time.monotonic() + 10, boxes)
    assert resolved == (
        "Item Qty Price Amount\n"
        "Binder 2 50,00 100,00\n"
        "Discount 1 -15,00 -15,00\n"
        "Total 85,00"
    )


def test_single_and_multi_row_wrapped_descriptions_grouped_sections_and_multi_part_footers():
    # 1) Single interior wrapped description (only Row 1 wraps; Rows 2 and 3 are single-line)
    # plus a 3-box footer ("TVA | 19% | 247,00" and "Total | general | 1547,00") directly below.
    wrapped_boxes = [
        _box("ORDER 55", 20, 10),
        _box("SKU", 20, 60, width=45),
        _box("Produs", 130, 60, width=90),
        _box("Cant.", 420, 60, width=55),
        _box("Pret", 540, 60, width=65),
        _box("Valoare", 670, 60, width=85),
        # Row 1 with wrapped 2nd line
        _box("C-1", 20, 110, width=40),
        _box("Ergonomic chair with", 130, 110, width=190),
        _box("4", 450, 110, width=20),
        _box("200,00", 540, 110, width=65),
        _box("800,00", 685, 110, width=70),
        _box("adjustable armrests", 130, 138, width=175),
        # Row 2 (single line)
        _box("C-2", 20, 195, width=40),
        _box("Standing desk", 130, 195, width=130),
        _box("1", 455, 195, width=15),
        _box("500,00", 540, 195, width=65),
        _box("500,00", 685, 195, width=70),
        # 3-box footer bands immediately beneath the table
        _box("Subtotal", 520, 250, width=75), _box("RON", 610, 250, width=40), _box("1300,00", 680, 250, width=75),
        _box("TVA", 520, 290, width=40), _box("19%", 575, 290, width=40), _box("247,00", 685, 290, width=70),
        _box("Total", 520, 330, width=50), _box("general", 580, 330, width=65), _box("1547,00", 680, 330, width=75),
    ]
    wrapped_out = extract._winrt_row_text(_winrt_payload(wrapped_boxes))
    assert "SKU Produs Cant. Pret Valoare" in wrapped_out
    assert "C-1 Ergonomic chair with adjustable armrests 4 200,00 800,00" in wrapped_out
    assert "C-2 Standing desk 1 500,00 500,00" in wrapped_out
    assert "1547,00" in wrapped_out

    # 2) Grouped table with section headers before first data row and mid-table,
    # plus a sparse row missing price & amount cells.
    grouped_boxes = [
        _box("PRICE SCHEDULE", 20, 10),
        _box("Cod", 20, 60, width=45),
        _box("Produs", 130, 60, width=90),
        _box("Cant.", 400, 60, width=55),
        _box("Pret", 520, 60, width=65),
        _box("Valoare", 650, 60, width=85),
        _box("Group: Paper Goods", 20, 105, width=180),
        _box("E-1", 20, 150, width=40), _box("Notebook A4", 130, 150, width=120),
        _box("7", 435, 150, width=18), _box("3,25", 535, 150, width=50), _box("22,75", 675, 150, width=60),
        _box("E-2", 20, 195, width=40), _box("Pencil HB", 130, 195, width=105),
        _box("40", 428, 195, width=25), _box("0,90", 535, 195, width=50), _box("36,00", 675, 195, width=60),
        _box("Group: Accessories", 20, 240, width=185),
        _box("E-3", 20, 285, width=40), _box("Optical mouse", 130, 285, width=130),
        _box("2", 435, 285, width=18), _box("45,00", 525, 285, width=60), _box("90,00", 675, 285, width=60),
        _box("E-4", 20, 330, width=40), _box("Keyboard", 130, 330, width=95), _box("1", 435, 330, width=18),
        _box("Grand total: 148,75", 20, 390, width=190),
    ]
    grouped_out = extract._winrt_row_text(_winrt_payload(grouped_boxes))
    assert "| Cod | Produs | Cant. | Pret | Valoare |" in grouped_out
    assert "Group: Paper Goods" in grouped_out
    assert "| E-1 | Notebook A4 | 7 | 3,25 | 22,75 |" in grouped_out
    assert "Group: Accessories" in grouped_out
    assert "| E-3 | Optical mouse | 2 | 45,00 | 90,00 |" in grouped_out
    assert "| E-4 | Keyboard | 1 | | |" in grouped_out
    assert "Grand total: 148,75" in grouped_out


def test_centered_columns_skewed_scan_rows_and_confusable_amount_recovery():
    # 1) Narrow centered quantities under a wide "Quantity" header + gradual 3.5px/col baseline skew
    # + confusable OCR amount ("IC2,oo" -> "102,00") confirmed by multi-scale reading.
    def skewed_invoice(scale: float, *, degraded: bool) -> str:
        s = scale
        rows = [
            # Wide header "Quantity" (x=320..440, mid=380), narrow centered digits (x=372..388, mid=380)
            _box("INVOICE 103", 20 * s, 15 * s, width=140 * s, h=18 * s),
            _box("Cod", 20 * s, 70 * s, width=50 * s, h=18 * s),
            _box("Produs", 130 * s, 73 * s, width=90 * s, h=18 * s),
            _box("Quantity", 320 * s, 76 * s, width=120 * s, h=18 * s),
            _box("Pret", 510 * s, 79 * s, width=70 * s, h=18 * s),
            _box("Valoare", 650 * s, 82 * s, width=95 * s, h=18 * s),
            # Row 1: D-1 | Binder | 12 | 8,50 | IC2,oo -> 102,00
            _box("D-1", 20 * s, 125 * s, width=45 * s, h=18 * s),
            _box("Binder", 130 * s, 128.5 * s, width=80 * s, h=18 * s),
            _box("12", 370 * s, 132 * s, width=20 * s, h=18 * s),
            _box("8,50", 520 * s, 135.5 * s, width=60 * s, h=18 * s),
            _box("IC2,oo" if degraded else "102,00", 665 * s, 139 * s, width=80 * s, h=18 * s),
            # Row 2: missing leading code | Uncoded labels | 5 | 4,00 | 20,00
            _box("Uncoded labels", 130 * s, 183 * s, width=130 * s, h=18 * s),
            _box("5", 373 * s, 186.5 * s, width=14 * s, h=18 * s),
            _box("4,00", 520 * s, 190 * s, width=60 * s, h=18 * s),
            _box("20,00", 675 * s, 193.5 * s, width=70 * s, h=18 * s),
            # Row 3: D-3 | Staples | 3 | 6,00 | 18,00
            _box("D-3", 20 * s, 235 * s, width=45 * s, h=18 * s),
            _box("Staples", 130 * s, 238.5 * s, width=85 * s, h=18 * s),
            _box("3", 373 * s, 242 * s, width=14 * s, h=18 * s),
            _box("6,00", 520 * s, 245.5 * s, width=60 * s, h=18 * s),
            _box("18,00", 675 * s, 249 * s, width=70 * s, h=18 * s),
        ]
        return _winrt_payload(rows, page_width=int(820 * s))

    recovered = extract._winrt_row_text(
        skewed_invoice(2.0, degraded=True),
        lambda sc: skewed_invoice(sc, degraded=False),
    )
    assert "| Cod | Produs | Quantity | Pret | Valoare |" in recovered
    assert "| D-1 | Binder | 12 | 8,50 | 102,00 |" in recovered
    assert "| | Uncoded labels | 5 | 4,00 | 20,00 |" in recovered
    assert "| D-3 | Staples | 3 | 6,00 | 18,00 |" in recovered


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows Job and WinRT OCR")
@pytest.mark.asyncio
async def test_native_windows_scanned_invoice_with_degraded_discount_streak_and_prose_control(monkeypatch):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    if extract._ocr_engine() is None:
        pytest.skip("no Windows OCR engine available")
    font_path = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "Fonts", "arial.ttf")
    if not os.path.isfile(font_path):
        pytest.skip("Arial test font unavailable")

    monkeypatch.setenv("NERVA_WORKSPACE_OCR", "1")
    monkeypatch.setenv("NERVA_WORKSPACE_KILLABLE_EXTRACTION", "1")
    monkeypatch.setenv("NERVA_WORKSPACE_OCR_LANG", "eng")

    font = ImageFont.truetype(font_path, 34)

    def render_pdf(rows_spec: list, degrade=None) -> bytes:
        im = Image.new("L", (1654, 2339), 255)
        dr = ImageDraw.Draw(im)
        y = 120
        for item in rows_spec:
            if isinstance(item, tuple):
                for x, txt, align in item:
                    w = dr.textlength(txt, font=font)
                    dr.text((x - w if align == "r" else x, y), txt, font=font, fill=0)
            else:
                dr.text((120, y), item, font=font, fill=0)
            y += 56
        if degrade is not None:
            degrade(dr)
        im = im.filter(ImageFilter.GaussianBlur(0.6))
        buf = BytesIO()
        im.convert("RGB").save(buf, "PDF", resolution=200)
        return buf.getvalue()

    def cols(code: str, prod: str, qty: str, price: str, amount: str):
        return ((120, code, "l"), (330, prod, "l"), (1050, qty, "r"), (1300, price, "r"), (1540, amount, "r"))

    # 1) Degraded invoice with streak over negative discount cell and Unicode minus return row
    invoice_pdf = render_pdf(
        [
            "SYNTHETIC INVOICE 201",
            "",
            cols("Cod", "Product", "Qty", "Pret", "Amount"),
            cols("A-100", "Copy paper", "10", "25,00", "250,00"),
            cols("A-200", "Toner return", "\u22121", "50,00", "\u221250,00"),
            cols("", "Discount 10%", "1", "-20,00", "-20,00"),
            "",
            "Subtotal: 200,00",
            "Discount: -20,00",
            "Total: 180,00",
        ],
        degrade=lambda dr: [
            dr.line((1440, 120 + 56 * 5 + 10, 1545, 120 + 56 * 5 + 30), fill=0, width=5),
            dr.point([(1460 + i * 3, 120 + 56 * 5 + 18) for i in range(25)], fill=255),
        ],
    )
    inv_res = await extract.extract_document(invoice_pdf, "pdf", timeout=60)
    inv_text = inv_res.segments[0].text
    assert "| A-100 | Copy paper | 10 | 25,00 | 250,00 |" in inv_text
    assert "| A-200 | Toner return | -1 | 50,00 | -50,00 |" in inv_text
    assert "| | Discount 10% | 1 | -20,00 | -20,00 |" in inv_text

    # 2) Prose negative control scan must never synthesize a table
    prose_pdf = render_pdf([
        "SERVICE AGREEMENT NOTICE",
        "",
        "Between Supplier Alpha and Client Beta regarding contract 91.",
        "Delivery window remains 14 calendar days from written confirmation.",
        "Late fee rate is capped at 0,10 percent per day of delay.",
        "Total retainer fee: 500,00 EUR.",
    ])
    prose_res = await extract.extract_document(prose_pdf, "pdf", timeout=60)
    prose_text = prose_res.segments[0].text
    assert "|" not in prose_text
    assert "500,00" in prose_text
