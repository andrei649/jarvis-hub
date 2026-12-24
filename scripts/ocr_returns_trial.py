#!/usr/bin/env python3
"""Repeat the discount and return trial: draw its four scans, and score this computer's OCR on them.

    python scripts/ocr_returns_trial.py --out DIR           draw the PDFs and their --expect files
    python scripts/ocr_returns_trial.py --out DIR --score   then read them as Workspace reads an upload

The recipe is in docs/benchmarks/2026-12-02-workshop-comparison.md, "Discounts and returns on two
pages". It does not record every description, so the files are not byte for byte those of December 4.
Scoring needs NERVA_WORKSPACE_KILLABLE_EXTRACTION=1 and NERVA_WORKSPACE_OCR=1 in the environment.
It exits with 0 only when every quantity was read or is marked as not read, whatever the row score.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HEADER = ("Description", "Quantity", "Unit price", "Discount", "Amount")
#: Two pages: (description, quantity, unit price, discount, amount), then the printed totals.
PAGES = (
    ((("Paper rolls", "4", "12.50", "0", "50.00"), ("Desk trays", "3", "15.20", "2.60", "43.00"),
      ("Blue folders", "8", "4.25", "4", "30.00"), ("Returned binder", "-1", "7.00", "0", "-7.00")),
     (("Subtotal", "116.00"),)),
    ((("Thermal ribbon", "5", "10.00", "1", "49.00"), ("Storage boxes", "2", "25.00", "0", "50.00"),
      ("Marker sets", "3", "8.00", "0.50", "23.50"), ("Returned labels", "-2", "3.25", "0", "-6.50")),
     (("Subtotal", "116.00"), ("Net", "232.00"), ("Tax", "46.40"), ("Grand total", "278.40"))),
)
SIZE = (2480, 3508)
FONT_SIZE = 46
LEFT, RIGHTS = 140, (1080, 1450, 1890, 2280)
SCANS = tuple((separator, dpi) for separator in (",", ".") for dpi in (110, 300))
#: How many printed rows the four scans hold.
ROWS = len(SCANS) * sum(len(rows) for rows, _ in PAGES)


def rows_of(page: int, separator: str) -> list[tuple[str, ...]]:
    return [(row[0], *(value.replace(".", separator) for value in row[1:])) for row in PAGES[page][0]]


def cells(page: int, separator: str) -> list[tuple[int, int | None, int, str]]:
    """``(row, right edge, y, text)`` of everything printed; no right edge means it starts at the left."""
    lines = [(370, HEADER), *zip(range(540, 1120, 145), rows_of(page, separator), strict=True)]
    out = [(number, None if col == 0 else RIGHTS[col - 1], y, text)
           for number, (y, values) in enumerate(lines) for col, text in enumerate(values)]
    for number, (label, amount) in enumerate(PAGES[page][1]):
        y = 1290 + 100 * number
        out += [(-1, None, y, label), (-1, RIGHTS[-1], y, amount.replace(".", separator))]
    return out


def boxes(page: int, separator: str, font) -> list[dict]:
    """Where each cell's ink is on the 2480-pixel page, as an engine that reads it perfectly reports it."""
    out = []
    for number, right, y, text in cells(page, separator):
        x = LEFT if right is None else right - font.getlength(text)
        left, top, end, bottom = font.getbbox(text)
        out.append({"row": number, "text": text, "x": x + left, "right": x + end, "y": y + top, "h": bottom - top})
    return out


def _font():
    from PIL import ImageFont

    for name in ("arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, FONT_SIZE), name
        except OSError:
            continue
    return ImageFont.load_default(size=FONT_SIZE), "Pillow's own font, not Arial"


def draw(separator: str, dpi: int, target: Path, font) -> None:
    from PIL import Image, ImageDraw

    images = []
    for page in range(len(PAGES)):
        image = Image.new("L", SIZE, 255)
        pen = ImageDraw.Draw(image)
        for _, right, y, text in cells(page, separator):
            pen.text((LEFT if right is None else right - font.getlength(text), y), text, fill=0, font=font)
        images.append(image if dpi == 300 else image.resize((909, 1286), Image.Resampling.LANCZOS))
    images[0].save(target, "PDF", resolution=dpi, save_all=True, append_images=images[1:])


def judge(page_text: str, rows: list[tuple[str, ...]]) -> list[str]:
    """For each printed row: ``exact``, ``marked``, ``quantity read``, ``SILENT`` or ``not found``."""
    from agents.core.workspace.extract import QUANTITY_MARKS
    from agents.core.workspace.ocr_check import _words, unmatched

    lines = page_text.splitlines()
    lost = unmatched([(n, _words(" ".join(row))) for n, row in enumerate(rows)], page_text)
    verdicts = []
    for number, row in enumerate(rows):
        name = _words(row[0])
        found = [line for line in lines if name == _words(line)[:len(name)]]
        if number not in lost:
            verdicts.append("exact")
        elif len(found) != 1 or sum(" ".join(_words(r[0])) in " ".join(_words(found[0])) for r in rows) != 1:
            verdicts.append("not found")
        elif any(mark in found[0] for mark in QUANTITY_MARKS):
            verdicts.append("marked")
        else:
            read = _words(found[0])[len(name):][:1]
            verdicts.append("quantity read" if read == _words(row[1]) else "SILENT")
    return verdicts


def score(files: list[tuple[str, Path]]) -> int:
    from agents.core.workspace import extract

    total: Counter[str] = Counter()
    for separator, path in files:
        try:
            result = asyncio.run(extract.extract_document(path.read_bytes(), "pdf"))
        except extract.ExtractionError as exc:
            print(f"{path.name}: not read ({exc.code}); run python -m agents.core.workspace ocr-check")
            total["not found"] += ROWS // len(SCANS)
            continue
        text = {segment.page: segment.text for segment in result.segments}
        for page in range(len(PAGES)):
            rows = rows_of(page, separator)
            verdicts = judge(text.get(page + 1, ""), rows)
            total.update(verdicts)
            for row, verdict in zip(rows, verdicts, strict=True):
                if verdict != "exact":
                    print(f"{path.name}: page {page + 1}, {' | '.join(row)}: {verdict}")
    print(f"exact rows: {total['exact']}/{ROWS}")
    print(f"rows whose quantity is marked: {total['marked']}")
    print(f"rows with another cell wrong, quantity right: {total['quantity read']}")
    print(f"rows with a missing or wrong quantity and no mark: {total['SILENT']}")
    print(f"rows that must be checked by eye: {total['not found']}")
    return 1 if total["SILENT"] or total["not found"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path, metavar="DIR", help="folder for the four PDFs")
    parser.add_argument("--score", action="store_true", help="read them with this computer's OCR and count")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    font, name = _font()
    print(f"font: {name}")
    files = []
    for separator, dpi in SCANS:
        stem = f"returns-{'comma' if separator == ',' else 'point'}-{dpi}dpi"
        path = args.out / f"{stem}.pdf"
        draw(separator, dpi, path, font)
        expected = [" | ".join(row) for page in range(len(PAGES)) for row in rows_of(page, separator)]
        (args.out / f"{stem}.txt").write_text("\n".join(expected) + "\n", encoding="utf-8", newline="\n")
        files.append((separator, path))
        print(f"drawn: {path}")
    return score(files) if args.score else 0


if __name__ == "__main__":
    raise SystemExit(main())
