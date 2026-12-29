"""``ocr-check``: does local OCR work here, and how well does it read my scans?

It names each missing part (:mod:`.ocr_parts`), reads a scan it draws itself and, with
``--pdf``, a file of the owner's, both through the hub's own
:func:`~agents.core.workspace.extract.extract_document`, so the same child process, page
clock and memory ceiling apply as to an upload. Nothing is stored, indexed or sent, and
no text of the file is printed: only counts, times and line numbers of ``--expect``.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

from agents.core.env_config import process_env
from agents.core.workspace import config, extract, ocr_parts
from agents.core.workspace.extract_process import MEMORY_LIMIT_BYTES

OK, FAILED, REFUSED = 0, 1, 2
#: One generated page per entry; its last word must come back from that page.
GENERATED_PAGES = (("NERVA OCR CHECK", "PAGE ONE"), ("NERVA OCR CHECK", "PAGE TWO"))
#: A cell of ``--expect`` that stands for any number of words.
ANYTHING = "..."
_MAX_EXPECT_BYTES = 1024 * 1024
_MAX_EXPECT_ROWS = 5000
_CEDILLAS = str.maketrans("şţ", "șț")
_MEMORY = f"{MEMORY_LIMIT_BYTES // (1024 * 1024)} MiB"
_WHY = {
    "timeout": f"a page took more than {extract.OCR_PAGE_TIMEOUT_SECONDS:g} s or the whole file more than "
               f"{extract.EXTRACT_TIMEOUT_SECONDS:g} s",
    "no_text": "a page gave no readable text, and one such page fails the whole file",
    "too_many_pages": f"more than {extract.MAX_OCR_PAGES} scanned pages, or more than "
                      f"{extract.MAX_PDF_PAGES} pages in all",
    "encrypted_pdf": "the PDF needs a password",
    "too_much_text": f"more text than Workspace keeps, or more than {_MEMORY} of memory",
    "invalid_file": "the file is damaged, or the engine failed on a page",
}


class BadInput(ValueError):
    """``--pdf`` or ``--expect`` cannot be used; the message says why."""


# ── the owner's files ────────────────────────────────────────────────────────────────

def _read(option: str, name: str, most: int, too_large: str) -> bytes:
    path = Path(name)
    try:
        if not path.is_file():
            raise BadInput(f"{option}: there is no such file, or this user may not see it")
        with path.open("rb") as handle:
            data = handle.read(most + 1)
    except OSError as exc:
        raise BadInput(f"{option}: the file cannot be read ({type(exc).__name__})") from exc
    if len(data) > most:
        raise BadInput(f"{option}: {too_large}")
    return data


def read_pdf(name: str) -> bytes:
    most = config.max_upload_bytes()
    data = _read("--pdf", name, most,
                 f"the file is larger than the {most // (1024 * 1024)} MiB that Workspace accepts")
    if not extract.content_matches("pdf", data):
        raise BadInput("--pdf: this is not a PDF; save an image as a PDF first, as Workspace needs it too")
    return data


def _words(line: str) -> list[str]:
    """A row as words to compare: letter case, table lines, the reader's own marks and cedillas do not count."""
    for mark in extract.QUANTITY_MARKS:
        line = line.replace(mark, " ")
    line = unicodedata.normalize("NFC", re.sub(r"[|;]", " ", line.replace("\u2026", ANYTHING)))
    line = line.casefold().translate(_CEDILLAS)
    # a minus sign the engine or the typist wrote as a dash
    return [re.sub(r"^[\u2212\u2013\u2014](?=\d)", "-", word) for word in line.split()]


def read_expected(name: str) -> list[tuple[int, list[str]]]:
    """``(line number, words)`` for each row of ``--expect``."""
    data = _read("--expect", name, _MAX_EXPECT_BYTES, "the file is larger than 1 MiB")
    if not extract.content_matches("txt", data):
        raise BadInput("--expect: this is not a text file")
    rows = [(number, words) for number, line in enumerate(extract.decode_text(data).splitlines(), 1)
            if (words := _words(line))]
    if not rows:
        raise BadInput("--expect: the file has no rows; write one row of the page on each line")
    if len(rows) > _MAX_EXPECT_ROWS:
        raise BadInput(f"--expect: the file has more than {_MAX_EXPECT_ROWS} rows")
    for number, words in rows:
        if not any(word != ANYTHING for word in words):
            raise BadInput(f"--expect: line {number} has nothing to compare")
    return rows


# ── the score ────────────────────────────────────────────────────────────────────────

def _same_row(expected: list[str], read: list[str]) -> bool:
    """Whether *read* is *expected* word for word, ``...`` standing for any words."""
    at = pos = retry = 0
    gap = -1        # where the last "..." is, and in retry the word it was last tried up to
    while pos < len(read):
        if at < len(expected) and expected[at] == ANYTHING:
            gap, retry = at, pos
            at += 1
        elif at < len(expected) and expected[at] == read[pos]:
            at += 1
            pos += 1
        elif gap >= 0:
            retry += 1
            at, pos = gap + 1, retry
        else:
            return False
    return all(word == ANYTHING for word in expected[at:])


def unmatched(rows: list[tuple[int, list[str]]], text: str) -> list[int]:
    """The line numbers of *rows* that no line of *text* holds. A line that was read counts
    for one row only, and the rows without ``...`` choose first."""
    read = [words for line in text.splitlines() if (words := _words(line))]
    lost = []
    for number, expected in sorted(rows, key=lambda row: ANYTHING in row[1]):
        found = next((at for at, words in enumerate(read) if _same_row(expected, words)), None)
        if found is None:
            lost.append(number)
        else:
            del read[found]
    return sorted(lost)


def scattered(rows: list[tuple[int, list[str]]], lost: list[int], text: str) -> list[int]:
    """The *lost* rows whose words were all read, only not on one line: read column by column."""
    read = Counter(_words(text))
    return [number for number, words in rows if number in lost
            and not Counter(word for word in words if word != ANYTHING) - read]


# ── reading ──────────────────────────────────────────────────────────────────────────

def generated_scan() -> bytes:
    """A PDF of pictures only: no text layer, so only OCR can read it."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=64)
    pages = []
    for lines in GENERATED_PAGES:
        page = Image.new("L", (1240, 1754), 255)
        draw = ImageDraw.Draw(page)
        for number, line in enumerate(lines):
            draw.text((140, 300 + 140 * number), line, fill=0, font=font)
        pages.append(page)
    out = io.BytesIO()
    pages[0].save(out, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    return out.getvalue()


def _extract(data: bytes) -> tuple[extract.Extracted | None, str, float]:
    """The text or ``None`` with the error code, and the seconds it took."""
    started = time.monotonic()
    try:
        result = asyncio.run(extract.extract_document(data, "pdf"))
        code = ""
    except extract.ExtractionError as exc:
        result, code = None, exc.code
    return result, code, time.monotonic() - started


def _refused(what: str, code: str, seconds: float) -> None:
    print(f"{what}: not read ({code}) after {seconds:.1f} s: {_WHY.get(code, 'no reason was given')}")


def _memory_line(limits: tuple[str, ...]) -> str:
    if "job_commit" in limits:
        return f"{_MEMORY} for the reading processes together, held by Windows"
    held = [f"{_MEMORY} for each reading process"] if "address_space" in limits else []
    held += [f"{_MEMORY} for them together, measured every 0.1 s"] if "rss_sampled" in limits else []
    return ", ".join(held) or "none on this system"


def _check_generated() -> bool | None:
    """``True`` when the drawn scan was read, ``False`` when its words differ, ``None`` when it failed."""
    result, code, seconds = _extract(generated_scan())
    if result is None:
        _refused("generated scan", code, seconds)
        return None
    read = {segment.page: segment.text.casefold() for segment in result.segments}
    lost = [str(page) for page, lines in enumerate(GENERATED_PAGES, 1)
            if lines[-1].split()[-1].casefold() not in read.get(page, "").split()]
    if lost:
        print(f"generated scan: {result.page_count} pages read in {seconds:.1f} s, but the words on page "
              f"{' and '.join(lost)} came back wrong")
        return False
    print(f"generated scan: {result.page_count} pages read correctly in {seconds:.1f} s")
    return True


def _check_file(data: bytes, rows: list[tuple[int, list[str]]] | None) -> bool:
    result, code, seconds = _extract(data)
    if result is None:
        _refused("your file", code, seconds)
        if rows:
            print(f"matched rows: 0/{len(rows)} (Workspace would keep no text of this file)")
        return False
    print(f"your file: {result.page_count} pages read in {seconds:.1f} s")
    print(f"memory limit: {_memory_line(result.limits)}")
    good = "ocr" in result.limits
    if not good:
        print("your file: it has a text layer on every page, so OCR was not used and this says nothing about OCR")
    if rows:
        text = "\n".join(segment.text for segment in result.segments)
        lost = unmatched(rows, text)
        print(f"matched rows: {len(rows) - len(lost)}/{len(rows)}")
        if lost:
            print(f"not matched: line {', '.join(map(str, lost))} of the --expect file")
            if apart := scattered(rows, lost, text):
                print(f"of these, line {', '.join(map(str, apart))}: every word was read, but not on one line")
            good = False
    return good


def _loads(name: str) -> str:
    """What is wrong with a Python package here; ``""`` when it loads."""
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as exc:
        return "is not installed" if exc.name == name else f"is installed but needs {exc.name}"
    except Exception as exc:  # noqa: BLE001 - a broken native library raises what it likes
        return f"is installed but cannot be loaded ({type(exc).__name__})"
    return ""


def _windows() -> bool:
    return sys.platform == "win32"


def run(pdf: str | None, expect: str | None, *, service_env_hint: str) -> int:
    """The command; returns its exit code."""
    try:
        if expect is not None and pdf is None:
            raise BadInput("--expect needs --pdf, the scan its rows are on")
        data = read_pdf(pdf) if pdf is not None else None
        rows = read_expected(expect) if expect is not None else None
    except BadInput as exc:
        print(f"error: {exc}", file=sys.stderr)
        return REFUSED
    parts = ocr_parts.look(process_env, package=_loads, python=sys.executable,
                           windows=_windows())
    if not config.enabled():
        print("note: NERVA_WORKSPACE is not on here, so Workspace takes no uploads")
    if parts.engine:
        name = "Tesseract" if parts.engine == "tesseract" else "the Windows reader"
        print(f"engine: {name} ({parts.program}), languages {parts.languages}")
    for note in parts.notes:
        print(f"note: {note}")
    wrong = (*parts.settings_off, *parts.missing)
    for part in wrong:
        print(f"missing: {part.part} {part.why}. Fix: {part.fix}")
    if wrong:
        print("NOT ready: nothing was read. Fix the lines above and run ocr-check again")
        if parts.settings_off:
            print(f"If the service has these settings, {service_env_hint}")
        return FAILED
    print(f"limits: {extract.OCR_PAGE_TIMEOUT_SECONDS:g} s a page, {extract.EXTRACT_TIMEOUT_SECONDS:g} s a "
          f"document, {extract.MAX_OCR_PAGES} scanned pages, {_MEMORY} of memory")
    generated = _check_generated()
    good = bool(generated)
    if data is not None and generated is not None:
        good = _check_file(data, rows) and good
    print("OCR works here. Check figures against the page" if good else
          "NOT ready: OCR did not read everything above" if not generated else
          "OCR works here, but not everything was read as expected")
    return OK if good else FAILED
