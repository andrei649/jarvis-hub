"""Text extraction from uploaded workspace documents (spec §6 "Uploads").

Every file handled here comes from an employee's browser and is parsed on the hub
host, so each format is opened with the narrowest safe tool:

* Office Open XML (``.docx`` / ``.xlsx``) is a ZIP package. It is unpacked only through
  :func:`agents.core.archive_safe.extract_zip_bytes` — member-count and byte caps,
  traversal and link refusal — into a private temporary directory, and its XML parts
  are parsed with ``defusedxml`` with DTDs forbidden, so entity expansion and external
  entities fail as ``invalid_file`` instead of reaching the parser. The large parts (the
  document body, worksheets, shared strings) are read incrementally, one paragraph,
  table, cell or string at a time, and everything already read is dropped: a parsed
  element costs ~100 bytes, so building the whole tree of a 100 MiB part — a few KiB
  once deflated — would take gigabytes. Every tree that is built (a small part, or one
  block of a large one) is capped at :data:`MAX_XML_NODES` elements and
  :data:`MAX_XML_DEPTH` levels, and the deadline is checked while parsing.
* PDFs are read with ``pypdf``, at most :data:`MAX_PDF_PAGES` pages. A PDF that opens
  without a password (owner restrictions only) is read like any viewer would read it;
  one that needs a password fails as ``encrypted_pdf``.
* Text formats (``.txt``, ``.md``, ``.csv``) are decoded as UTF-8 (with or without a
  BOM), else as cp1250 — the Windows code page Romanian offices still export CSV in.

By default extraction runs on a small thread pool of its own, bounded at
:data:`EXTRACT_TIMEOUT_SECONDS`, and the worker also checks that deadline between pages,
rows and sheets. A parser stuck within one page cannot be stopped in that mode.
With ``NERVA_WORKSPACE_KILLABLE_EXTRACTION=1`` (default off), PDF/DOCX instead use
killable children with a POSIX address-space cap where supported; see
:mod:`.extract_process`. Optional OCR is available only in that child.
Every failure is an
:class:`ExtractionError` carrying one stable ``code`` from :data:`ERROR_CODES`; the
document row stores it and the UI translates it.

Tables (DOCX tables, every XLSX sheet, CSV files) are rendered as Markdown tables with
the first row as the header, because both the retrieval index and the model read
them as text, and a Markdown table keeps rows and columns legible to both.
"""

from __future__ import annotations

import asyncio
import codecs
import csv
import functools
import io
import json
import logging
import math
import posixpath
import re
import shutil
import signal
import subprocess  # nosec B404 - fixed system executable argv inside Job child, never a shell
import sys
import tempfile
import threading
import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import groupby, pairwise
from pathlib import Path
from statistics import median
from typing import Protocol

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, iterparse
from pypdf import PasswordType, PdfReader

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, extract_zip_bytes
from agents.core.env_config import env_flag, env_str, truthy
from agents.core.workspace.ocr_parts import TESS_TO_BCP47

logger = logging.getLogger("nerva.workspace.extract")

#: Accepted kinds (the lower-cased extension without its dot) and their MIME types.
MIME_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "csv": "text/csv",
    "txt": "text/plain",
    "md": "text/markdown",
}
ALLOWED_EXTENSIONS: tuple[str, ...] = tuple(f".{kind}" for kind in MIME_TYPES)

MAX_PDF_PAGES = 500
MAX_OCR_PAGES = 50
OCR_PAGE_TIMEOUT_SECONDS = 20.0
OCR_RENDER_SCALE = 2.0
EXTRACT_TIMEOUT_SECONDS = 60.0
#: Upper bound on the extracted text of one document (about 4 000 dense pages). Beyond
#: it the index and every prompt built from it would be dominated by one file.
MAX_TEXT_CHARS = 10_000_000
OOXML_LIMITS = ArchiveLimits(max_members=2000, max_bytes=100 * 1024 * 1024)
MAX_SHEET_COLUMNS = 16_384  # Excel's own limit (column XFD)
#: Elements in one parsed tree: a small part, or one paragraph / table / cell / shared
#: string of a large one (~50-150 MB at most). A 5 000-row Word table fits.
MAX_XML_NODES = 500_000
#: Nesting depth of any XML part; real documents stay far below (nested tables, text
#: boxes and content controls included).
MAX_XML_DEPTH = 256
_TICK_EVERY_NODES = 4096

#: Every code an extraction failure can carry (stored in ``documents.error``).
ERROR_CODES = frozenset({
    "invalid_file", "encrypted_pdf", "too_many_pages", "no_text", "timeout", "too_much_text",
})

_OOXML_MARKERS = {"docx": b"word/", "xlsx": b"xl/", "pptx": b"ppt/"}
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"
_PDF_HEADER_WINDOW = 1024  # readers accept the header anywhere in the first KiB
_SNIFF_BYTES = 8192
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_CSV_DELIMITERS = ",;\t|"
# csv.Sniffer's regexes backtrack quadratically on quote-heavy input and, like every
# regex, hold the GIL while they run (a crafted 16 KiB sample froze the hub for 5 s), so
# it only ever sees the first complete lines of the first 4 KiB.
_CSV_SNIFF_CHARS = 4096
_CSV_SNIFF_LINES = 20
#: Excel caps number format codes at 255 characters; longer ones are cut before parsing.
_MAX_FORMAT_CODE = 255
_TICK_EVERY_ROWS = 256

# Text cleaning: line separators become newlines; other control characters, lone
# surrogates, BOMs, soft hyphens and zero-width spaces are dropped.
_LINE_BREAKS = re.compile(r"[\x0b\x0c\x85\u2028\u2029]")
_DROPPED = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\u00ad\u200b\ud800-\udfff\ufeff\ufffe\uffff]")
_INNER_SPACES = re.compile(r"(?<=\S) {2,}")
_BLANK_LINES = re.compile(r"\n{3,}")
_HAS_WORD = re.compile(r"[^\W_]")
_CELL_REF = re.compile(r"([A-Za-z]{1,3})")
# Spreadsheet number formats: literal text, escapes, padding/fill and [bracketed]
# sections carry no date or time meaning.
_FORMAT_LITERALS = re.compile(r'"[^"]*"|\\.|[_*].|\[[^\]]*\]')
_BUILTIN_DATE_FORMATS = frozenset({14, 15, 16, 17, *range(27, 37), *range(50, 59)})
_BUILTIN_DATETIME_FORMATS = frozenset({22})
_BUILTIN_TIME_FORMATS = frozenset({18, 19, 20, 21, 45, 46, 47})
_BUILTIN_PERCENT_FORMATS = frozenset({9, 10})
_MAX_EXCEL_SERIAL = 2_958_465  # 9999-12-31

#: Extraction is CPU-bound pure Python, so more threads add no throughput under the
#: GIL; a pool of its own keeps a burst of large uploads from filling the default
#: executor that password hashing and the rest of the hub share.
EXTRACTION_THREADS = 2
_POOL = ThreadPoolExecutor(max_workers=EXTRACTION_THREADS, thread_name_prefix="nerva-ws-extract")


class ExtractionError(Exception):
    """An upload that cannot be turned into text; ``code`` is stored on the document.

    ``detail`` is for the server log only (it may name a part of the user's file);
    ``page_count`` is kept when the failure happened after the pages were counted.
    """

    def __init__(self, code: str, detail: str = "", *, page_count: int | None = None) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.page_count = page_count


@dataclass(frozen=True)
class Segment:
    """A run of extracted text; ``page`` is the 1-based PDF page, else ``None``."""

    page: int | None
    text: str


@dataclass(frozen=True)
class Extracted:
    """The text of one document, in reading order."""

    segments: tuple[Segment, ...]
    page_count: int | None
    #: Enforced isolation limits; empty for the legacy pool. Platform gaps are explicit.
    limits: tuple[str, ...] = ()

    @property
    def char_count(self) -> int:
        return sum(len(segment.text) for segment in self.segments)

    @property
    def from_scan(self) -> bool:
        """Whether OCR read any page of it."""
        return "ocr" in self.limits

    @property
    def worded_pages(self) -> int:
        """How many pages have readable text."""
        return len({s.page for s in self.segments if _HAS_WORD.search(s.text)})


class _XmlNode(Protocol):
    """The slice of ``xml.etree`` elements this module reads (defusedxml returns them)."""

    tag: str
    text: str | None

    def __iter__(self) -> Iterator[_XmlNode]: ...

    def get(self, key: str, default: str | None = None) -> str | None: ...

    def items(self) -> Sequence[tuple[str, str]]: ...

    def remove(self, child: _XmlNode) -> None: ...


class _Guard:
    """The deadline and the text budget of one extraction, checked as it goes."""

    def __init__(self, seconds: float | None, max_chars: int) -> None:
        self._deadline = None if seconds is None else time.monotonic() + seconds
        self._chars_left = max_chars

    def tick(self) -> None:
        """``timeout`` once the deadline has passed (called between pages, rows, sheets)."""
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise ExtractionError("timeout", "extraction ran past its deadline")

    def remaining(self) -> float | None:
        """Seconds until the document deadline, if one exists."""
        return None if self._deadline is None else max(0.0, self._deadline - time.monotonic())

    def spend(self, chars: int) -> None:
        """``too_much_text`` once the document's text exceeds :data:`MAX_TEXT_CHARS`."""
        self._chars_left -= chars
        if self._chars_left < 0:
            raise ExtractionError("too_much_text", "the document holds too much text")


# ── kinds, magic numbers, decoding ───────────────────────────────────────────────────

def kind_for_filename(filename: str) -> str | None:
    """The kind of *filename* by its extension (case-insensitive), or ``None``."""
    kind = posixpath.splitext(filename)[1].lower().lstrip(".")
    return kind if kind in MIME_TYPES else None


def content_matches(kind: str, data: bytes) -> bool:
    """Whether *data* looks like a *kind* file (the magic-number check of §6).

    PDF needs ``%PDF-`` in its first KiB; DOCX/XLSX must be a ZIP naming
    ``[Content_Types].xml`` and their own part folder (a renamed workbook is not a
    document); text kinds must not be binary — no NUL byte early on unless a UTF-16 BOM
    explains it, and not a PDF or ZIP under a text extension.
    """
    if kind == "pdf":
        return _PDF_MAGIC in data[:_PDF_HEADER_WINDOW]
    if kind in _OOXML_MARKERS:
        return (data.startswith(_ZIP_MAGIC) and b"[Content_Types].xml" in data
                and _OOXML_MARKERS[kind] in data)
    if kind not in MIME_TYPES:
        return False
    head = data[:_SNIFF_BYTES]
    if head.startswith(_UTF16_BOMS):
        return True
    return not head.startswith((_PDF_MAGIC, _ZIP_MAGIC)) and b"\x00" not in head


def decode_text(data: bytes) -> str:
    """Bytes of a text file → ``str``: UTF-8 (BOM or not), UTF-16 with a BOM, else cp1250.

    A UTF-8 file with a handful of stray bytes stays UTF-8 (those bytes become U+FFFD):
    re-reading all of it as cp1250 would garble every diacritic instead.
    """
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if data.startswith(_UTF16_BOMS):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        lenient = data.decode("utf-8", errors="replace")
        replaced = lenient.count("\ufffd")
        multibyte = len(lenient) - len(lenient.encode("ascii", "ignore")) - replaced
        if multibyte > replaced * 20:
            return lenient
        return data.decode("cp1250", errors="replace")


def _strip_line_ends(text: str) -> str:
    """*text* without spaces and tabs at the end of its lines.

    Done line by line: the regex ``[ \t]+\n`` backtracks quadratically over a long run
    of blanks with no line break after it, holding the GIL — a 1 MB file of tabs would
    freeze every thread of the hub for half an hour.
    """
    return "\n".join(line.rstrip(" \t") for line in text.split("\n"))


def clean_text(text: str) -> str:
    """Normalize extracted text: NFC, ``\\n`` line ends, no control characters, tidy spaces."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _DROPPED.sub("", _LINE_BREAKS.sub("\n", text))
    text = unicodedata.normalize("NFC", text).replace("\u00a0", " ")
    text = _strip_line_ends(_INNER_SPACES.sub(" ", text))
    return _BLANK_LINES.sub("\n\n", text).strip()


def _table_cell(value: str) -> str:
    return " ".join(value.split()).replace("|", "\\|")


def _row_line(cells: Sequence[str]) -> str:
    return "|" + "|".join(f" {cell} " if cell else " " for cell in cells) + "|"


def markdown_table(rows: Sequence[Sequence[str]]) -> str:
    """*rows* as a Markdown table (first row = header); empty rows and columns dropped."""
    cleaned = [[_table_cell(cell) for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    if not cleaned:
        return ""
    width = max(len(row) for row in cleaned)
    used = [col for col in range(width) if any(col < len(row) and row[col] for row in cleaned)]
    table = [[row[col] if col < len(row) else "" for col in used] for row in cleaned]
    lines = [_row_line(table[0]), _row_line(["---"] * len(used))]
    lines.extend(_row_line(row) for row in table[1:])
    return "\n".join(lines)


def _single(text: str) -> tuple[Segment, ...]:
    return (Segment(None, text),) if text else ()


# ── PDF ──────────────────────────────────────────────────────────────────────────────

def _needs_password(reader: PdfReader) -> bool:
    """True unless the PDF opens with the empty user password (owner restrictions only)."""
    try:
        return reader.decrypt("") == PasswordType.NOT_DECRYPTED
    except Exception as exc:  # unsupported algorithm or a damaged encryption dictionary
        logger.info("PDF decryption refused (%s)", type(exc).__name__)
        return True


def _page_text(reader: PdfReader, index: int) -> str:
    try:
        return reader.pages[index].extract_text() or ""
    except MemoryError:
        # A resource ceiling is a document failure, never a silently omitted page.
        raise
    except Exception as exc:  # one damaged page must not lose the whole document
        logger.warning("PDF page %d could not be read (%s); it is skipped",
                       index + 1, type(exc).__name__)
        return ""


def _pdf(data: bytes, guard: _Guard, *, allow_ocr: bool = False,
         progress: Callable[[str, int, float, int], None] | None = None) -> Extracted:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and _needs_password(reader):
            raise ExtractionError("encrypted_pdf", "the PDF needs a password")
        count = len(reader.pages)
    except ExtractionError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed input
        raise ExtractionError("invalid_file", f"unreadable PDF ({type(exc).__name__})") from exc
    if count > MAX_PDF_PAGES:
        raise ExtractionError("too_many_pages", f"{count} pages", page_count=count)
    page_texts: list[str] = []
    segments: list[Segment] = []
    for index in range(count):
        guard.tick()
        text = clean_text(_page_text(reader, index))
        guard.spend(len(text))
        page_texts.append(text)
        if text:
            segments.append(Segment(index + 1, text))
    extracted = Extracted(tuple(segments), page_count=count)
    missing = [index for index, text in enumerate(page_texts) if not _HAS_WORD.search(text)]
    if allow_ocr and missing:
        if len(missing) == count:
            return _ocr_pdf(data, count, guard, progress=progress) or extracted
        return _ocr_pdf(
            data,
            count,
            guard,
            progress=progress,
            existing_pages=page_texts,
            missing_indices=missing,
        ) or extracted
    return extracted


@contextmanager
def _ocr_render_limit(seconds: float) -> Iterator[None]:
    """Interrupt a POSIX render at its page deadline; the child owns this timer."""
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        yield
        return
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_remaining, previous_interval = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()

    def expired(signum: int, frame: object) -> None:
        raise TimeoutError("OCR render exhausted the page budget")

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_remaining > 0:
            left = max(1e-6, previous_remaining - (time.monotonic() - started))
            signal.setitimer(signal.ITIMER_REAL, left, previous_interval)


_WINRT_OCR_PS1 = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods()
$asTaskGeneric = ($methods | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ($methods | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]
function Await-Op($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfPageRenderOptions,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime] | Out-Null

$pdfPath = $args[0]
$pageIndex = [uint32]$args[1]
$scale = [double]$args[2]
$langTag = $args[3]

$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($pdfPath)) ([Windows.Storage.StorageFile])
$pdf = Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
if ($pageIndex -ge $pdf.PageCount) {
    throw "Page index out of range"
}
$page = $pdf.GetPage($pageIndex)
$stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
$opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
$opts.DestinationWidth = [uint32]([Math]::Max(800, [int]($page.Size.Width * $scale)))
$renderOp = $page.RenderToStreamAsync($stream, $opts)
$asTaskAction.Invoke($null, @($renderOp)).Wait(-1) | Out-Null
$stream.Seek(0)
$decoder = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$engine = $null
if ($langTag) {
    foreach ($candidate in ($langTag -split ',' | Where-Object { $_ })) {
        try {
            $langObj = New-Object Windows.Globalization.Language($candidate)
            if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($langObj)) {
                $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langObj)
                if ($null -ne $engine) { break }
            }
        } catch {}
    }
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    $fallbackLang = New-Object Windows.Globalization.Language('en-US')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($fallbackLang)
}
if ($null -eq $engine) {
    throw "No Windows Media OCR language pack available"
}
$ocr = Await-Op ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$lines = [System.Collections.Generic.List[object]]::new()
$alphaMap = @{}
$outText = $ocr.Text
if ($ocr.Text.Length -le 1000000) {
    $lineCount = 0
    $missingBoxes = $false
    foreach ($line in $ocr.Lines) {
        if (++$lineCount -gt 10000) { break }
        $words = @($line.Words)
        if ($words.Count -eq 0) { $missingBoxes = $true; break }
        $rect = $words[0].BoundingRect
        $last = $words[-1].BoundingRect
        $obj = [pscustomobject]@{ text = $line.Text; x = $rect.X; right = ($last.X + $last.Width); y = $rect.Y; h = $rect.Height }
        $lines.Add($obj)
        $bestW = $null
        foreach ($wd in $words) {
            if ($wd.Text -match '^[A-Za-z]{4,}$' -and ($null -eq $bestW -or $wd.Text.Length -gt $bestW.Text.Length)) {
                $bestW = $wd
            }
        }
        if ($null -ne $bestW) {
            $alphaMap[$obj] = @{ x = $bestW.BoundingRect.X; w = $bestW.BoundingRect.Width }
        }
    }
    if ($lineCount -gt 10000 -or $missingBoxes) { $lines.Clear() }
}
if ($lines.Count -ge 8 -and $lines.Count -le 400) {
    try {
        Add-Type -AssemblyName System.Drawing
        if (-not ('NervaOcrCellHelper' -as [type])) {
            Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;

public static class NervaOcrCellHelper {
    public static int[] FindInkBounds(Bitmap src, int cx, int cy, int cw, int ch) {
        int x0 = Math.Max(0, cx), y0 = Math.Max(0, cy);
        int x1 = Math.Min(src.Width, cx + cw), y1 = Math.Min(src.Height, cy + ch);
        if (x1 <= x0 || y1 <= y0) return null;
        int minX = x1, maxX = -1, minY = y1, maxY = -1, count = 0;
        for (int y = y0; y < y1; y++) {
            for (int x = x0; x < x1; x++) {
                Color c = src.GetPixel(x, y);
                if (c.R < 200 || c.G < 200 || c.B < 200) {
                    count++;
                    if (x < minX) minX = x;
                    if (x > maxX) maxX = x;
                    if (y < minY) minY = y;
                    if (y > maxY) maxY = y;
                }
            }
        }
        if (count < 10 || maxX - minX < 3 || maxY - minY < 3) return null;
        return new int[] { minX, maxX, minY, maxY, count };
    }

    private static Bitmap CleanStreak(Bitmap src, int cx, int cy, int cw, int ch) {
        int scaleFactor = ch < 56 ? 2 : 1;
        int w = cw * scaleFactor, h = ch * scaleFactor;
        Bitmap cell = new Bitmap(w, h);
        using (Graphics g = Graphics.FromImage(cell)) {
            g.Clear(Color.White);
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.DrawImage(src, new Rectangle(0, 0, w, h), new Rectangle(cx, cy, cw, ch), GraphicsUnit.Pixel);
        }
        int[,] lum = new int[w, h];
        bool[,] dark = new bool[w, h];
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                Color c = cell.GetPixel(x, y);
                int l = (c.R + c.G + c.B) / 3;
                lum[x, y] = l;
                dark[x, y] = (l < 215);
            }
        }
        for (int y = 1; y < h - 1; y++) {
            for (int x = 1; x < w - 1; x++) {
                if (!dark[x, y]) {
                    int nb = 0;
                    for (int dy = -1; dy <= 1; dy++)
                        for (int dx = -1; dx <= 1; dx++)
                            if ((dx != 0 || dy != 0) && lum[x + dx, y + dy] < 160) nb++;
                    if (nb >= 5) {
                        dark[x, y] = true;
                        lum[x, y] = 40;
                        cell.SetPixel(x, y, Color.FromArgb(40, 40, 40));
                    }
                }
            }
        }
        int maxThin = Math.Max(5, (int)Math.Round(h * 0.25));
        int[,] vRun = new int[w, h];
        for (int x = 0; x < w; x++) {
            int y = 0;
            while (y < h) {
                if (!dark[x, y]) { y++; continue; }
                int y2 = y;
                while (y2 < h && dark[x, y2]) y2++;
                int len = y2 - y;
                for (int k = y; k < y2; k++) vRun[x, k] = len;
                y = y2;
            }
        }
        int ix0 = w, ix1 = -1;
        for (int x = 0; x < w; x++)
            for (int y = 0; y < h; y++)
                if (dark[x, y]) { if (x < ix0) ix0 = x; if (x > ix1) ix1 = x; }
        if (ix1 - ix0 < h) return cell;
        int spanW = ix1 - ix0 + 1;

        double bestScore = 0;
        int bestY0 = -1, bestY1 = -1;
        int maxDelta = (int)(h * 0.75);
        for (int y0 = 3; y0 < h - 3; y0++) {
            for (int y1 = Math.Max(3, y0 - maxDelta); y1 <= Math.Min(h - 4, y0 + maxDelta); y1++) {
                int hits = 0, thinHits = 0;
                double darkSum = 0;
                for (int x = ix0; x <= ix1; x++) {
                    int ly = y0 + (y1 - y0) * (x - ix0) / Math.Max(1, spanW - 1);
                    bool near = false, thin = false;
                    int darkest = 255;
                    for (int dy = -2; dy <= 2; dy++) {
                        int yy = ly + dy;
                        if (yy >= 0 && yy < h && dark[x, yy]) {
                            near = true;
                            if (vRun[x, yy] <= maxThin) thin = true;
                            if (lum[x, yy] < darkest) darkest = lum[x, yy];
                        }
                    }
                    if (near) { hits++; darkSum += (255 - darkest) / 255.0; }
                    if (thin) thinHits++;
                }
                double score = hits + thinHits + darkSum;
                if (thinHits >= (int)(spanW * 0.40) && hits >= (int)(spanW * 0.75) && score > bestScore) {
                    bestScore = score; bestY0 = y0; bestY1 = y1;
                }
            }
        }
        if (bestY0 >= 0) {
            List<int> openThick = new List<int>();
            List<double> resid = new List<double>();
            for (int x = ix0; x <= ix1; x++) {
                double lyF = bestY0 + (double)(bestY1 - bestY0) * (x - ix0) / Math.Max(1, spanW - 1);
                int ly = (int)Math.Round(lyF);
                if (ly >= 0 && ly < h && dark[x, ly] && vRun[x, ly] <= maxThin) {
                    int yTop = ly, yBot = ly;
                    while (yTop > 0 && dark[x, yTop - 1]) yTop--;
                    while (yBot + 1 < h && dark[x, yBot + 1]) yBot++;
                    int len = yBot - yTop + 1;
                    if (len <= maxThin) {
                        openThick.Add(len);
                        resid.Add(0.5 * (yTop + yBot) - lyF);
                    }
                }
            }
            openThick.Sort();
            resid.Sort();
            int medThick = openThick.Count > 0 ? openThick[openThick.Count / 2] : (maxThin / 2);
            double dyOff = resid.Count > 0 ? resid[resid.Count / 2] : 0.0;
            int halfBand = medThick / 2 + 2;
            for (int x = ix0; x <= ix1; x++) {
                int ly = (int)Math.Round(bestY0 + dyOff + (double)(bestY1 - bestY0) * (x - ix0) / Math.Max(1, spanW - 1));
                for (int dy = -halfBand; dy <= halfBand; dy++) {
                    int yy = ly + dy;
                    if (yy >= 0 && yy < h) {
                        cell.SetPixel(x, yy, Color.White);
                    }
                }
            }
            int maxShift = Math.Max(2, medThick / 2 + 1);
            for (int x = ix0; x <= ix1; x++) {
                int ly = (int)Math.Round(bestY0 + dyOff + (double)(bestY1 - bestY0) * (x - ix0) / Math.Max(1, spanW - 1));
                int ty = ly - halfBand - 1;
                int by = ly + halfBand + 1;
                if (ty < 0 || by >= h || lum[x, ty] >= 155) continue;
                int bestBx = -1, bestDist = 999;
                for (int dx = -maxShift; dx <= maxShift; dx++) {
                    int bx = x + dx;
                    if (bx >= 0 && bx < w && lum[bx, by] < 155) {
                        int d = Math.Abs(dx);
                        if (d < bestDist) { bestDist = d; bestBx = bx; }
                    }
                }
                if (bestBx >= 0) {
                    int steps = by - ty;
                    for (int s = 1; s < steps; s++) {
                        int px = (int)Math.Round(x + (double)(bestBx - x) * s / steps);
                        int py = ty + s;
                        if (px >= 0 && px < w && py >= 0 && py < h) {
                            cell.SetPixel(px, py, Color.FromArgb(25, 25, 25));
                        }
                    }
                }
            }
        }
        return cell;
    }

    public static byte[] BuildSandwichPng(Bitmap page, int ax, int ay, int aw, int ah, int cx, int cy, int cw, int ch, double scaleOut, bool cleanStreak, out int midLeft, out int midRight) {
        int gap = 20;
        int padX = 24, padY = 32;
        int rowH = Math.Max(ah, ch);
        int x1 = (int)Math.Round(padX * scaleOut);
        int w1 = Math.Max(1, (int)Math.Round(aw * scaleOut));
        int h1 = Math.Max(1, (int)Math.Round(rowH * scaleOut));
        int gScaled = Math.Max(5, (int)Math.Round(gap * scaleOut));
        int x2 = x1 + w1 + gScaled;
        int w2 = Math.Max(1, (int)Math.Round(cw * scaleOut));
        int x3 = x2 + w2 + gScaled;
        int totalW = x3 + w1 + x1;
        int dy = (int)Math.Round(padY * scaleOut);
        int totalH = h1 + dy * 2;
        midLeft = x1 + w1 + 2;
        midRight = x3 - 2;
        using (Bitmap cellSrc = cleanStreak ? CleanStreak(page, cx, cy, cw, ch) : null)
        using (Bitmap outBmp = new Bitmap(totalW, totalH)) {
            using (Graphics g = Graphics.FromImage(outBmp)) {
                g.Clear(Color.White);
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.DrawImage(page, new Rectangle(x1, dy, w1, h1), new Rectangle(ax, cy, aw, rowH), GraphicsUnit.Pixel);
                if (cellSrc != null) {
                    g.DrawImage(cellSrc, new Rectangle(x2, dy, w2, h1), new Rectangle(0, 0, cellSrc.Width, cellSrc.Height), GraphicsUnit.Pixel);
                } else {
                    g.DrawImage(page, new Rectangle(x2, dy, w2, h1), new Rectangle(cx, cy, cw, rowH), GraphicsUnit.Pixel);
                }
                g.DrawImage(page, new Rectangle(x3, dy, w1, h1), new Rectangle(ax, cy, aw, rowH), GraphicsUnit.Pixel);
            }
            using (MemoryStream ms = new MemoryStream()) {
                outBmp.Save(ms, System.Drawing.Imaging.ImageFormat.Png);
                return ms.ToArray();
            }
        }
    }
}
"@
        }
        function Read-Sandwich([System.Drawing.Bitmap]$gdi, [int]$ax, [int]$ay, [int]$aw, [int]$ah, [int]$cx, [int]$cy, [int]$cw, [int]$ch, [double]$sc, [bool]$clean) {
            $ml = 0; $mr = 0
            $png = [NervaOcrCellHelper]::BuildSandwichPng($gdi, $ax, $ay, $aw, $ah, $cx, $cy, $cw, $ch, $sc, $clean, [ref]$ml, [ref]$mr)
            $ras = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
            $ws = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForWrite($ras)
            $ws.Write($png, 0, $png.Length); $ws.Flush()
            $ras.Seek(0)
            $dec2 = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $sb2 = Await-Op ($dec2.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $res2 = Await-Op ($engine.RecognizeAsync($sb2)) ([Windows.Media.Ocr.OcrResult])
            $ras.Dispose()
            $picked = @()
            foreach ($ln in $res2.Lines) {
                foreach ($wd in $ln.Words) {
                    $wx0 = $wd.BoundingRect.X
                    $wx1 = $wx0 + $wd.BoundingRect.Width
                    if ($wx1 -gt $ml -and $wx0 -lt $mr) {
                        $picked += $wd.Text
                    }
                }
            }
            return ((($picked -join ' ').Trim() -replace '[\u2212\u2013\u2014]', '-') -replace '^-\s+(?=\d)', '-')
        }

        $hs = @($lines | ForEach-Object { [double]$_.h } | Sort-Object)
        $medH = $hs[[int]($hs.Count / 2)]
        $sortedY = @($lines | Sort-Object { $_.y })
        $bands = [System.Collections.Generic.List[object]]::new()
        foreach ($item in $sortedY) {
            if ($bands.Count -eq 0 -or ($item.y - $bands[$bands.Count - 1][0].y) -gt ($medH * 0.75)) {
                $bands.Add([System.Collections.Generic.List[object]]::new())
            }
            $bands[$bands.Count - 1].Add($item)
        }
        for ($bi = 0; $bi -lt $bands.Count; $bi++) {
            $bands[$bi] = @($bands[$bi] | Sort-Object { $_.x })
        }
        $qtySet = @('qty','quantity','cantitate','cant','buc')
        $hdrIdx = -1
        for ($bi = 0; $bi -lt $bands.Count; $bi++) {
            $b = $bands[$bi]
            if ($b.Count -ge 4 -and $b.Count -le 8) {
                $overlap = $false
                for ($ci = 0; $ci -lt ($b.Count - 1); $ci++) {
                    if ($b[$ci].right -ge $b[$ci + 1].x) { $overlap = $true; break }
                }
                if (-not $overlap) {
                    foreach ($c in $b) {
                        $hk = $c.text.Trim().TrimEnd('.', ':').ToLowerInvariant()
                        if ($qtySet -contains $hk) { $hdrIdx = $bi; break }
                    }
                }
            }
            if ($hdrIdx -ge 0) { break }
        }
        if ($hdrIdx -ge 0) {
            $hdr = $bands[$hdrIdx]
            $colCount = $hdr.Count
            $colLeft = New-Object double[] $colCount
            $colRight = New-Object double[] $colCount
            $qtyCol = -1
            for ($ci = 0; $ci -lt $colCount; $ci++) {
                $colLeft[$ci] = [double]$hdr[$ci].x
                $colRight[$ci] = [double]$hdr[$ci].right
                $hk = $hdr[$ci].text.Trim().TrimEnd('.', ':').ToLowerInvariant()
                if ($qtySet -contains $hk) { $qtyCol = $ci }
            }
            $tol = $medH * 1.5
            $dataBandIndices = @()
            for ($bi = $hdrIdx + 1; $bi -lt $bands.Count; $bi++) {
                $b = $bands[$bi]
                if ($b.Count -eq 1) {
                    if ($bi + 1 -lt $bands.Count -and $bands[$bi + 1].Count -ge 2 -and ($b[0].y - $bands[$bi - 1][0].y) -le ($medH * 4.75)) {
                        continue
                    }
                    break
                }
                $firstTxt = $b[0].text.Trim().ToLowerInvariant()
                if ($firstTxt -match '^(total|subtotal|discount:|tva|vat)\b') { break }
                if (($bi -gt ($hdrIdx + 1)) -and (($b[0].y - $bands[$bi - 1][0].y) -gt ($medH * 4.75))) { break }
                $dataBandIndices += $bi
                foreach ($cell in $b) {
                    for ($ci = 0; $ci -lt $colCount; $ci++) {
                        if ([Math]::Abs($cell.x - $hdr[$ci].x) -le $tol -or [Math]::Abs($cell.right - $hdr[$ci].right) -le $tol) {
                            if ($cell.x -lt $colLeft[$ci]) { $colLeft[$ci] = [double]$cell.x }
                            if ($cell.right -gt $colRight[$ci]) { $colRight[$ci] = [double]$cell.right }
                            break
                        }
                    }
                }
            }
            if ($dataBandIndices.Count -ge 2) {
                $stream.Seek(0)
                $netRead = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
                $gdiBmp = New-Object System.Drawing.Bitmap($netRead)
                $lowResWords = $null
                $cropsLeft = 16
                $modified = $false
                try {
                    foreach ($bi in $dataBandIndices) {
                        if ($cropsLeft -le 0) { break }
                        $b = $bands[$bi]
                        $anchor = $null
                        foreach ($cand in $b) {
                            if ($alphaMap.ContainsKey($cand) -and ($null -eq $anchor -or $alphaMap[$cand].w -gt $alphaMap[$anchor].w)) {
                                $anchor = $cand
                            }
                        }
                        if ($null -eq $anchor) {
                            foreach ($cand in $b) {
                                if ($cand.text -match '[A-Za-z]{3,}' -and ($null -eq $anchor -or $cand.text.Length -gt $anchor.text.Length)) {
                                    $anchor = $cand
                                }
                            }
                        }
                        if ($null -eq $anchor) { continue }
                        $rowY = [int][Math]::Max(0, [Math]::Floor($anchor.y - $medH * 0.18))
                        $rowH = [int][Math]::Ceiling($medH * 1.42)
                        $axFull = [int][Math]::Max(0, [Math]::Floor($anchor.x))
                        $awFull = [int][Math]::Max(20, [Math]::Ceiling($anchor.right - $anchor.x))
                        if ($alphaMap.ContainsKey($anchor)) {
                            $axRaw = [int][Math]::Max(0, [Math]::Floor($alphaMap[$anchor].x))
                            $awRaw = [int][Math]::Max(16, [Math]::Ceiling($alphaMap[$anchor].w))
                        } else {
                            $axRaw = $axFull
                            $awRaw = $awFull
                        }
                        $aInk = [NervaOcrCellHelper]::FindInkBounds($gdiBmp, $axRaw, $rowY, $awRaw, $rowH)
                        if ($null -ne $aInk) {
                            $ax = $aInk[0]; $aw = ($aInk[1] - $aInk[0] + 1)
                        } else {
                            $ax = $axRaw; $aw = $awRaw
                        }
                        $ah = $rowH
                        for ($ci = 0; $ci -lt $colCount; $ci++) {
                            if ($cropsLeft -le 0) { break }
                            $sLeft = [int][Math]::Max(0, [Math]::Floor($colLeft[$ci] - $medH * 0.6))
                            $sRight = [int][Math]::Min($gdiBmp.Width, [Math]::Ceiling($colRight[$ci] + $medH * 0.6))
                            if ($ci -gt 0) {
                                $prevGuard = [int][Math]::Ceiling($colRight[$ci - 1] + 6)
                                if ($sLeft -lt $prevGuard) { $sLeft = $prevGuard }
                            }
                            if ($ci + 1 -lt $colCount) {
                                $nextGuard = [int][Math]::Floor($colLeft[$ci + 1] - 6)
                                if ($sRight -gt $nextGuard) { $sRight = $nextGuard }
                            }
                            if ($sRight -le ($sLeft + 8)) { continue }
                            $existing = $null
                            foreach ($cell in $b) {
                                if ($cell.right -gt $sLeft -and $cell.x -lt $sRight) { $existing = $cell; break }
                            }
                            $isMoneyCol = ($qtyCol -ge 0 -and $ci -gt $qtyCol)
                            $isQtyCol = ($ci -eq $qtyCol)
                            $isCodeCol = ($ci -eq 0 -and $qtyCol -gt 0)
                            if ($null -eq $existing) {
                                if (-not ($isMoneyCol -or $isQtyCol -or $isCodeCol)) { continue }
                                $ink = [NervaOcrCellHelper]::FindInkBounds($gdiBmp, $sLeft, $rowY, ($sRight - $sLeft), $rowH)
                                if ($null -eq $ink) { continue }
                                $ix = $ink[0]
                                $iw = ($ink[1] - $ink[0] + 1)
                                $val = ''
                                if ($isMoneyCol) {
                                    $mLeft = [int][Math]::Max($sLeft, [Math]::Min([Math]::Floor($colLeft[$ci] - $medH * 0.2), $ix - 4))
                                    $mRight = [int][Math]::Min($sRight, [Math]::Max([Math]::Ceiling($colRight[$ci] + $medH * 0.5), $ix + $iw + 4))
                                    $cropsLeft--
                                    $val = Read-Sandwich $gdiBmp $axFull $rowY $awFull $ah $mLeft $rowY ($mRight - $mLeft) $rowH 1.0 $true
                                    if ($val -notmatch '^[\-]?\d+[.,]\d{2}$' -and $cropsLeft -gt 0) {
                                        $cropsLeft--
                                        $val = Read-Sandwich $gdiBmp $axFull $rowY $awFull $ah $ix $rowY $iw $rowH 0.75 $false
                                    }
                                } else {
                                    $cropsLeft--
                                    $val = Read-Sandwich $gdiBmp $ax $rowY $aw $ah $ix $rowY $iw $rowH 0.75 $false
                                    if (-not $val -and $cropsLeft -gt 0) {
                                        $cropsLeft--
                                        $val = Read-Sandwich $gdiBmp $ax $rowY $aw $ah $ix $rowY $iw $rowH 0.5 $false
                                    }
                                }
                                $ok = ($isQtyCol -and $val -match '^[\-]?\d{1,8}$') -or
                                      ($isMoneyCol -and $val -match '^[\-]?\d+[.,]\d{2}$') -or
                                      ($isCodeCol -and $val -match '^[A-Za-z0-9][A-Za-z0-9._/|\-]{0,23}$' -and $val -match '[A-Za-z0-9]')
                                if ($ok) {
                                    $lines.Add([pscustomobject]@{ text = $val; x = [double]$ink[0]; right = [double]($ink[1] + 1); y = [double]$anchor.y; h = [double]$anchor.h })
                                    $modified = $true
                                }
                            } elseif ($isMoneyCol -and $existing.text -notmatch '^[\-\u2212\u2013\u2014]?\d+[.,]\d{2}$') {
                                if ($null -eq $lowResWords -and $bmp.PixelWidth -gt 1700) {
                                    $lowStream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
                                    $lowOpts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
                                    $lowOpts.DestinationWidth = [uint32]800
                                    $lowOp = $page.RenderToStreamAsync($lowStream, $lowOpts)
                                    $asTaskAction.Invoke($null, @($lowOp)).Wait(-1) | Out-Null
                                    $lowStream.Seek(0)
                                    $lowDec = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($lowStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                                    $lowSb = Await-Op ($lowDec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
                                    $lowOcr = Await-Op ($engine.RecognizeAsync($lowSb)) ([Windows.Media.Ocr.OcrResult])
                                    $lowScale = [double]$bmp.PixelWidth / [double]$lowSb.PixelWidth
                                    $lowResWords = @()
                                    foreach ($lln in $lowOcr.Lines) {
                                        $lwds = @($lln.Words)
                                        if ($lwds.Count -gt 0) {
                                            $lr0 = $lwds[0].BoundingRect; $lr1 = $lwds[-1].BoundingRect
                                            $lowResWords += [pscustomobject]@{
                                                text = ($lln.Text -replace '[\u2212\u2013\u2014]', '-')
                                                x = ($lr0.X * $lowScale)
                                                right = (($lr1.X + $lr1.Width) * $lowScale)
                                                y = ($lr0.Y * $lowScale)
                                            }
                                        }
                                    }
                                    $lowStream.Dispose()
                                }
                                if ($null -ne $lowResWords) {
                                    foreach ($lw in $lowResWords) {
                                        if ([Math]::Abs($lw.y - $existing.y) -le ($medH * 0.75) -and ([Math]::Abs($lw.x - $existing.x) -le $tol -or [Math]::Abs($lw.right - $existing.right) -le $tol)) {
                                            if ($lw.text -match '^[\-]?\d+[.,]\d{2}$') {
                                                $existing.text = $lw.text
                                                $modified = $true
                                            }
                                            break
                                        }
                                    }
                                }
                            } elseif ($isCodeCol -and $existing.text -match '^[A-Za-z]+[\._/\-][A-Za-z0-9]+$' -and $existing.text -notmatch '[\._/\-]\d+$') {
                                $cInk = [NervaOcrCellHelper]::FindInkBounds($gdiBmp, [int][Math]::Max(0, [Math]::Floor($existing.x - 4)), $rowY, [int][Math]::Ceiling($existing.right - $existing.x + 8), $rowH)
                                if ($null -ne $cInk) {
                                    $cropsLeft--
                                    $val = Read-Sandwich $gdiBmp $ax $rowY $aw $ah $cInk[0] $rowY ($cInk[1] - $cInk[0] + 1) $rowH 0.75 $false
                                    if ($val -match '^[A-Za-z]+[\._/\-]\d+$') {
                                        $existing.text = $val
                                        $modified = $true
                                    }
                                }
                            }
                        }
                    }
                } finally {
                    $gdiBmp.Dispose()
                }
                if ($modified) {
                    $outText = ($lines | ForEach-Object { $_.text }) -join ' '
                }
            }
        }
    } catch {}
}
[Console]::Out.Write((@{ text = $outText; lines = @($lines); width = $bmp.PixelWidth } | ConvertTo-Json -Depth 3 -Compress))
"""

_OCR_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_MINUS_PREFIXES = ("-", "\u2212", "\u2013", "\u2014")
_QTY_HEADERS = {"qty", "quantity", "cantitate", "cant", "buc"}
_DISCOUNT_HEADERS = {"discount", "reducere", "disc"}
_TOTAL_HEADERS = {"total", "grand total", "total general", "total de plata", "total de plată"}
_TAX_HEADERS = {"tva", "vat", "tax", "taxa", "taxă"}
_CONFUSABLE_CODE_MAP = str.maketrans({
    "O": "0", "o": "0", "I": "1", "l": "1", "|": "1",
    "S": "5", "s": "5", "B": "8", "Z": "2",
})
_STRICT_ZERO_ONE_MAP = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})
_CONFUSABLE_AMOUNT_CHARS = frozenset("OoCcDQI|lSsBZz")
_CONFUSABLE_AMOUNT_MAP = str.maketrans({
    "O": "0", "o": "0", "C": "0", "c": "0", "D": "0", "Q": "0",
    "I": "1", "l": "1", "|": "1",
    "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2",
})


def _strip_sign(value: str) -> tuple[int, str]:
    for prefix in _MINUS_PREFIXES:
        if value.startswith(prefix):
            rest = value[len(prefix):]
            stripped = rest.lstrip(" ")
            return -1, stripped if stripped[:1].isdigit() else rest
    if len(value) >= 3 and value[0] == "(" and value[-1] == ")":
        inner = value[1:-1].strip()
        if inner[:1].isdigit():
            return -1, inner
    return 1, value


def _is_signed_ocr_number(value: str) -> bool:
    _, unsigned = _strip_sign(value.strip())
    return bool(_OCR_NUMBER.fullmatch(unsigned))


def _header_key(text: str) -> str:
    return text.strip().rstrip(".:").casefold()


def _match_column(cell: dict, edges: dict[str, list[float]], mids: list[float], tolerance: float) -> int | None:
    matches: set[int] = set()
    for edge, axis in edges.items():
        lo = bisect_left(axis, cell[edge] - tolerance)
        hi = bisect_right(axis, cell[edge] + tolerance)
        matches.update(range(lo, hi))
    if len(matches) == 1:
        return matches.pop()
    if matches or not mids:
        return None
    mid = (cell["x"] + cell["right"]) / 2
    width = len(mids)
    for col in range(bisect_left(mids, mid - tolerance), bisect_right(mids, mid + tolerance)):
        if ((col == 0 or cell["x"] > edges["right"][col - 1] + tolerance)
                and (col == width - 1 or cell["right"] < edges["x"][col + 1] - tolerance)):
            matches.add(col)
    return matches.pop() if len(matches) == 1 else None


def _aligned_numeric_table(rows: list[list[dict]], tolerance: float) -> list[list[dict]] | None:
    """Match either edge to a unique column, allowing gaps but never guessing a value."""
    edges = {"x": [cell["x"] for cell in rows[0]]}
    mids: list[float] = []
    if all("right" in cell for row in rows for cell in row):
        if any(a["right"] >= b["x"] for row in rows for a, b in pairwise(row)):
            return None
        edges["right"] = [cell["right"] for cell in rows[0]]
        mids = [(cell["x"] + cell["right"]) / 2 for cell in rows[0]]
    if any(b - a <= tolerance for axis in edges.values() for a, b in pairwise(axis)):
        return None

    width = len(rows[0])
    qty_cols = {i for i, cell in enumerate(rows[0]) if i and _header_key(cell["text"]) in _QTY_HEADERS}
    col_numbers = [0] * width
    cells = [rows[0]]
    present_leads = 0
    missing_leads = 0
    numeric_rows = 0
    for row in rows[1:]:
        if len(row) == 1:
            cells.append(row)
            continue
        # Bound padding even for pages with many spurious column anchors.
        if len(row) * 2 < width and not (qty_cols and len(row) >= 2):
            return None
        values = [{"text": ""} for _ in range(width)]
        previous = -1
        numbers = 0
        for cell in row:
            column = _match_column(cell, edges, mids, tolerance)
            if column is None or column <= previous:
                return None
            values[column] = cell
            previous = column
            if column and _is_signed_ocr_number(cell["text"]):
                numbers += 1
                col_numbers[column] += 1
        has_named_qty = bool(
            qty_cols
            and any(_valid_qty(values[q]["text"]) for q in qty_cols)
            and any(values[i]["text"] for i in range(1, min(qty_cols)))
        )
        if len(row) * 2 < width and not has_named_qty:
            return None
        if not values[0]["text"]:
            # Lost leading identifiers need not detach otherwise aligned numeric rows
            # when at least two complete rows still anchor the table, or when the
            # entire leading identifier column is empty across a headed table.
            if width < 4 or not values[1]["text"] or (numbers < 2 and not has_named_qty):
                return None
            if numbers >= 2:
                missing_leads += 1
        else:
            present_leads += 1
            if numbers >= 2:
                numeric_rows += 1
        cells.append(values)
    if sum(count >= 2 for count in col_numbers[1:]) < 2:
        return None
    if present_leads == 0 and qty_cols and missing_leads >= 2:
        return cells
    if numeric_rows < 2 or missing_leads > numeric_rows:
        return None
    return cells


_MONEY = re.compile(r"[0-9]{1,10}[.,][0-9]{2}")


def _winrt_table(output: str, quantity_anchor: tuple[dict, float] | None = None) -> tuple[str, dict, list[list[dict]]]:
    page = json.loads(output)
    original = page["text"]
    lines = page.get("lines", [])
    # A partial set of boxes must never discard words or punctuation from the full reading.
    if (not isinstance(lines, list) or not lines
            or not all(isinstance(c, dict) and isinstance(c.get("text"), str) for c in lines)
            or original.split() != " ".join(c["text"] for c in lines).split()):
        return original, page, []
    tables: list[list[list[dict]]] = []
    text = _layout_rows(original, lines, tables)
    if not tables and quantity_anchor and len(lines) <= 10_000:
        # A smaller rendering can lose the quantity heading. Use the original
        # position only to check alignment. The blank anchor supplies no text.
        cell, width = quantity_anchor
        scale = page["width"] / width
        anchor = {k: cell[k] * scale for k in ("x", "right", "y", "h")}
        _layout_rows(original, [*lines, dict(anchor, text="")], tables)
    return text, page, tables[0] if len(tables) == 1 else []


def _same_grid(grid: list[list[dict]], other: list[list[dict]], ratio: float) -> bool:
    # Check physical row and column positions even if both readings have the same shape.
    if len(grid) != len(other):
        return False
    for row, peer in zip(grid, other, strict=True):
        if len(row) != len(peer):
            return False
        anchor = next(c for c in row if "y" in c)
        for cell, peer_cell in zip(row, peer, strict=True):
            if "y" not in peer_cell:
                continue
            ref_y = cell["y"] if "y" in cell else anchor["y"]
            tol_y = anchor["h"] * (0.75 if "y" in cell else 0.95)
            if abs(ref_y - peer_cell["y"] * ratio) > tol_y:
                return False
    return all(abs(a["x"] - b["x"] * ratio) <= a["h"]
               for a, b in zip(grid[0], other[0], strict=True))


def _cents(value: str) -> int:
    sign, unsigned = _strip_sign(value)
    return sign * int(unsigned[:-3] + unsigned[-2:])


def _discount_cents(discount: str, separator: str) -> int | None:
    _, unsigned = _strip_sign(discount)
    if _MONEY.fullmatch(unsigned):
        return abs(_cents(discount)) if unsigned[-3] == separator else None
    if re.fullmatch(r"[0-9]{1,8}", unsigned):
        return int(unsigned) * 100
    return None


def _valid_qty(value: str) -> bool:
    sign, digits = _strip_sign(value)
    return bool(re.fullmatch(r"[0-9]{1,8}", digits)) and not (sign < 0 and int(digits) == 0)


def _matches_line_amount(qty: str, price: str, amount: str, discount: str | None = None) -> bool:
    qty_sign, qty_digits = _strip_sign(qty)
    price_sign, price_unsigned = _strip_sign(price)
    amt_sign, amt_unsigned = _strip_sign(amount)
    if (not _valid_qty(qty) or not _MONEY.fullmatch(price_unsigned)
            or not _MONEY.fullmatch(amt_unsigned) or price_unsigned[-3] != amt_unsigned[-3]
            or (price_sign < 0 and int(price_unsigned[:-3] + price_unsigned[-2:]) == 0)
            or (amt_sign < 0 and int(amt_unsigned[:-3] + amt_unsigned[-2:]) == 0)):
        return False
    expected = qty_sign * int(qty_digits) * _cents(price)
    if discount is not None:
        disc_cents = _discount_cents(discount, price_unsigned[-3])
        if disc_cents is None:
            return False
        expected -= disc_cents
    return expected == _cents(amount)


def _discount_column(header: list[dict]) -> bool:
    return (len(header) >= 5 and _header_key(header[-4]["text"]) in _QTY_HEADERS
            and _header_key(header[-2]["text"]) in _DISCOUNT_HEADERS)


def _strip_diacritics(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def _valid_text_cell(text: str) -> bool:
    return (
        bool(text)
        and len(text) <= 80
        and any(ch.isalpha() for ch in text)
        and not _is_signed_ocr_number(text)
        and all(ch.isalnum() or ch in " -./(),'" for ch in text)
    )


def _same_code_skeleton(a: str, b: str) -> bool:
    return (
        bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,23}", a))
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,23}", b))
        and any(ch.isdigit() for ch in b)
        and a.translate(_CONFUSABLE_CODE_MAP).upper() == b.translate(_CONFUSABLE_CODE_MAP).upper()
    )


def _suspect_code(code: str, peer_codes: list[str]) -> bool:
    if not code or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,23}", code):
        return False
    parts = re.split(r"[._/-]+", code)
    if len(parts) >= 2:
        # e.g. 5KU-01 (digit leading a letter prefix) or SKU-O1 / SKU-0l (confusable letter in numeric suffix)
        if re.fullmatch(r"[0-9]+[A-Za-z]+", parts[0]):
            return True
        for seg in parts[1:]:
            if len(seg) >= 2 and any(c in "OoIl|SsBZ" for c in seg) and seg.translate(_CONFUSABLE_CODE_MAP).isdigit():
                return True
        prefix = code[: len(parts[0]) + 1]
        suffix = code[len(parts[0]) + 1 :]
        peer_parts = [re.split(r"[._/-]+", p) for p in peer_codes if p and p != code]
        if (
            any(len(pp) == len(parts) and pp[-1].isdigit() for pp in peer_parts)
            and not suffix.isdigit()
            and suffix.translate(_CONFUSABLE_CODE_MAP).isdigit()
        ):
            return True
        if any(p[: len(prefix)] != prefix and _same_code_skeleton(p[: len(prefix)] + "0", prefix + "0")
               for p in peer_codes if len(p) > len(prefix)):
            return True
    return False


def _amount_digits_replaceable(old_unsigned: str, val_digits: str) -> bool:
    # 1) Missing or non-digit separator (e.g. "450", "3t00", "4.50" on a comma table)
    if (re.fullmatch(r"[0-9]{1,10}[a-zA-Z.,:; ]?[0-9]{2}", old_unsigned)
            and re.sub("[^0-9]", "", old_unsigned) == val_digits):
        return True
    # 2) Decimal comma/dot misread as '1' or '7' (e.g. "4150" for "4,50")
    if (
        len(old_unsigned) == len(val_digits) + 1
        and old_unsigned.isdigit()
        and old_unsigned[-3] in "17"
        and old_unsigned[:-3] + old_unsigned[-2:] == val_digits
    ):
        return True
    # 3) Classic OCR letter/digit confusables inside a decimal figure (e.g. "IC2,oo" for "102,00")
    if any(ch in _CONFUSABLE_AMOUNT_CHARS for ch in old_unsigned):
        folded = old_unsigned.translate(_CONFUSABLE_AMOUNT_MAP)
        if (re.fullmatch(r"[0-9]{1,10}[.,:; ]?[0-9]{2}", folded)
                and re.sub("[^0-9]", "", folded) == val_digits):
            return True
    return False


def _repaired_zero_one_codes(table: list[list[dict]]) -> dict[int, str]:
    """Map row index -> repaired SKU for O/0 and I/l/|/1 confusables when sibling rows share prefix+digits."""
    if not table or len(table[0]) < 4 or _is_signed_ocr_number(table[0][0]["text"]):
        return {}
    parsed: list[tuple[int, str, str]] = []
    digit_lengths: dict[str, set[int]] = {}
    tainted_prefixes: set[str] = set()
    for row_idx, row in enumerate(table[1:], start=1):
        if len(row) <= 1 or not row[0]["text"]:
            continue
        code = row[0]["text"]
        match = re.fullmatch(r"([A-Za-z]{1,8}[._/-])([A-Za-z0-9|]{1,12})", code)
        if not match:
            continue
        prefix, suffix = match.group(1), match.group(2)
        if suffix.isdigit():
            digit_lengths.setdefault(prefix, set()).add(len(suffix))
        elif set(suffix) <= set("0123456789OoIl|"):
            parsed.append((row_idx, prefix, suffix))
        else:
            tainted_prefixes.add(prefix)
    repairs: dict[int, str] = {}
    for row_idx, prefix, suffix in parsed:
        lengths = digit_lengths.get(prefix)
        if lengths and prefix not in tainted_prefixes and len(suffix) in lengths:
            repairs[row_idx] = prefix + suffix.translate(_STRICT_ZERO_ONE_MAP)
    return repairs


def _confirm_amounts(row: list[dict], first: list[dict], second: list[dict]) -> bool:
    # Arithmetic can veto a reading. Only the two matching printed strings can supply digits.
    qty, price, amount = (c["text"] for c in first[-3:])
    if (any(a["text"] != b["text"] for a, b in zip(first[-3:], second[-3:], strict=True))
            or qty != row[-3]["text"] or not _matches_line_amount(qty, price, amount)):
        return False
    for cell, value in zip(row[-2:], (price, amount), strict=True):
        old = cell["text"]
        if old == value:
            continue
        old_sign, old_unsigned = _strip_sign(old)
        val_sign, val_unsigned = _strip_sign(value)
        val_digits = val_unsigned[:-3] + val_unsigned[-2:]
        if old_sign != val_sign or not _amount_digits_replaceable(old_unsigned, val_digits):
            return False
    row[-2]["text"], row[-1]["text"] = price, amount
    return True


def _footer_labelled_amounts(page: dict, grid: list[list[dict]]) -> list[tuple[str, dict]] | None:
    last = grid[-1][-1]
    if "y" not in last:
        return None
    tail = sorted(
        (c for c in page["lines"] if c["y"] > last["y"] + last["h"]),
        key=lambda c: (c["y"], c["x"]),
    )
    if not tail or len(tail) > 12:
        return None
    footer_bands: list[list[dict]] = []
    for cell in tail:
        if not footer_bands or cell["y"] - footer_bands[-1][0]["y"] > last["h"] * 0.75:
            footer_bands.append([])
        footer_bands[-1].append(cell)
    if len(footer_bands) > 4 or any(not (2 <= len(band) <= 3) for band in footer_bands):
        return None
    pairs: list[tuple[str, dict]] = []
    for band in footer_bands:
        *labels, amount = sorted(band, key=lambda c: c["x"])
        if (any(abs(lbl["y"] - amount["y"]) > last["h"] for lbl in labels)
                or labels[-1].get("right", labels[-1]["x"]) >= amount["x"]
                or abs(last["x"] - amount["x"]) > last["h"]):
            return None
        joined = " ".join(lbl["text"] for lbl in labels)
        pairs.append((_header_key(joined), amount))
    return pairs


def _printed_total(page: dict, grid: list[list[dict]]) -> dict | None:
    # Only a separate, labelled amount directly below the final column qualifies.
    pairs = _footer_labelled_amounts(page, grid)
    if not pairs:
        return None
    heading = _header_key(grid[0][-1]["text"])
    matched: dict | None = None
    for key, amount in pairs:
        if key == heading or key in _TOTAL_HEADERS:
            matched = amount
    return matched


def _printed_tax(page: dict, grid: list[list[dict]]) -> dict | None:
    pairs = _footer_labelled_amounts(page, grid)
    if not pairs:
        return None
    matched: dict | None = None
    for key, amount in pairs:
        if key in _TAX_HEADERS:
            matched = amount
    return matched


def _confirm_total(
    total: dict | None,
    first: dict | None,
    second: dict | None,
    rows: list[list[dict]],
    tax: dict | None = None,
) -> None:
    if not total or not first or not second:
        return
    old, value = total["text"], first["text"]
    old_sign, old_unsigned = _strip_sign(old)
    val_sign, val_unsigned = _strip_sign(value)
    if (old_sign != val_sign or not _MONEY.fullmatch(val_unsigned) or value != second["text"]):
        return
    digits = val_unsigned[:-3] + val_unsigned[-2:]
    digits_ok = (
        (bool(re.fullmatch("[0-9]+", old_unsigned))
         and len(old_unsigned) == len(digits)
         and sum(x != y for x, y in zip(old_unsigned, digits, strict=True)) <= 1)
        or _amount_digits_replaceable(old_unsigned, digits)
    )
    if not digits_ok:
        return
    amounts = [row[-1]["text"] for row in rows]
    if not all(_strip_sign(v)[1][-3] == val_unsigned[-3] for v in amounts):
        return
    line_cents = sum(map(_cents, amounts))
    tax_cents = 0
    if tax is not None:
        _, tax_unsigned = _strip_sign(tax["text"])
        if _MONEY.fullmatch(tax_unsigned) and tax_unsigned[-3] == val_unsigned[-3]:
            tax_cents = _cents(tax["text"])
    if line_cents == _cents(value) or (tax_cents != 0 and line_cents + tax_cents == _cents(value)):
        total["text"] = value


def _winrt_row_text(output: str, retry: Callable[[float], str] | None = None) -> str:
    """Retry only a single aligned table with decimal amounts and questionable cells."""
    text, page, grid = _winrt_table(output)
    if retry is None or not grid or len(grid[0]) < 4:
        return text
    data = [row for row in grid[1:] if len(row) > 1]
    discounted = _discount_column(grid[0])
    amounts = [c["text"] for row in data for c in row[-2:]]
    separators = [u[-3] for v in amounts if _MONEY.fullmatch(u := _strip_sign(v)[1])]
    if len(separators) < 2:
        return text
    sep_counts = Counter(separators)
    dominant_sep, dominant_count = sep_counts.most_common(1)[0]
    if dominant_count < 2 or len(separators) - dominant_count > 1:
        return text

    def valid_discount(val: str) -> bool:
        return _discount_cents(val, dominant_sep) is not None

    def valid_discount_row(row: list[dict]) -> bool:
        disc = row[-2]["text"]
        _, disc_unsigned = _strip_sign(disc)
        if _MONEY.fullmatch(disc_unsigned) and disc_unsigned[-3] == dominant_sep:
            return True
        return bool(
            re.fullmatch(r"[0-9]{1,8}", disc_unsigned)
            and _matches_line_amount(row[-4]["text"], row[-3]["text"], row[-1]["text"], disc)
        )

    if discounted:
        if all(valid_discount_row(row) for row in data):
            return text
        broken = True
    else:
        qty_named = _header_key(grid[0][-3]["text"]) in _QTY_HEADERS
        qty_values = [row[-3]["text"] for row in data]
        if not any(map(_valid_qty, qty_values)):
            return text
        if not all(_valid_qty(v) or (not v and qty_named) for v in qty_values):
            return text
        missing_qty = any(not v for v in qty_values)
        broken = missing_qty or any(
            not _MONEY.fullmatch(u := _strip_sign(v)[1]) or u[-3] != dominant_sep
            for v in amounts
        )
        peer_codes = [row[0]["text"] for row in data]
        suspect_codes = any(_suspect_code(row[0]["text"], peer_codes) for row in data)
        if not broken and not suspect_codes and all(c["text"] for row in data for c in row[:-3]):
            return text
    try:
        # Smaller renderings can separate punctuation. Keep more detail for missing words.
        anchor = (grid[0][-3], page["width"]) if broken and not discounted else None
        _, a, first = _winrt_table(retry(1.125), anchor)
        _, b, second = _winrt_table(retry(1.0 if broken else 1.375), anchor)
        ratio = page["width"] / a["width"]
        other_ratio = page["width"] / b["width"]
        if (not (ratio > 1 and other_ratio > 1 and ratio != other_ratio)
                or not _same_grid(grid, first, ratio)
                or not _same_grid(grid, second, other_ratio)):
            return text
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ZeroDivisionError):
        return text

    def add_cell(left: dict, right: dict, height: float) -> None:
        if ("right" in left and "right" in right
                and abs(left["x"] * ratio - right["x"] * other_ratio) <= height):
            box = {k: left[k] * ratio for k in ("x", "right", "y", "h")}
            page["lines"].append(dict(box, text=left["text"], recovered=True))

    if discounted:
        # Only recover an unreadable discount when both readings reproduce the printed row.
        headers = [[c["text"] for c in table[0]] for table in (grid, first, second)]
        if not headers[0] == headers[1] == headers[2]:
            return text
        for row, left, right in zip(grid[1:], first[1:], second[1:], strict=True):
            if len(row) == 1 or not row[0]["text"] or valid_discount_row(row):
                continue
            discount = left[-2]["text"]
            expected = [c["text"] for c in row]
            expected[-2] = discount
            if (expected == [c["text"] for c in left] == [c["text"] for c in right]
                    and valid_discount(discount)
                    and _matches_line_amount(expected[-4], expected[-3], expected[-1], discount)):
                if row[-2]["text"]:
                    row[-2]["text"] = discount
                else:
                    add_cell(left[-2], right[-2], row[0]["h"])
        return _layout_rows(text, page["lines"])

    confirmed = True
    for row, left, right in zip(grid[1:], first[1:], second[1:], strict=True):
        if len(row) == 1:
            continue
        anchor_h = next(c["h"] for c in row if "h" in c)
        if (not row[-3]["text"]
                and left[-3]["text"] == right[-3]["text"]
                and _valid_qty(left[-3]["text"])
                and _matches_line_amount(left[-3]["text"], left[-2]["text"], left[-1]["text"])):
            add_cell(left[-3], right[-3], anchor_h)
            row[-3]["text"] = left[-3]["text"]
        if (any(not c["text"] for c in row[-2:])
                and row[-3]["text"] == left[-3]["text"] == right[-3]["text"]
                and left[-2]["text"] == right[-2]["text"]
                and left[-1]["text"] == right[-1]["text"]
                and _strip_sign(left[-1]["text"])[1][-3:-2] == dominant_sep
                and _matches_line_amount(left[-3]["text"], left[-2]["text"], left[-1]["text"])):
            ok_pair = True
            for cell, lcell in zip(row[-2:], left[-2:], strict=True):
                old = cell["text"]
                if not old or old == lcell["text"]:
                    continue
                old_sign, old_unsigned = _strip_sign(old)
                val_sign, val_unsigned = _strip_sign(lcell["text"])
                val_digits = val_unsigned[:-3] + val_unsigned[-2:]
                if old_sign != val_sign or not _amount_digits_replaceable(old_unsigned, val_digits):
                    ok_pair = False
                    break
            if ok_pair:
                for idx_tail in (-2, -1):
                    if not row[idx_tail]["text"]:
                        add_cell(left[idx_tail], right[idx_tail], anchor_h)
                        row[idx_tail]["text"] = left[idx_tail]["text"]
                    else:
                        row[idx_tail]["text"] = left[idx_tail]["text"]
            else:
                confirmed = False
        elif _strip_sign(left[-1]["text"])[1][-3:-2] != dominant_sep or not _confirm_amounts(row, left, right):
            confirmed = False
        if not row[0]["text"]:
            code = left[0]["text"]
            if (code and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,23}", code)
                    and any(ch.isalnum() for ch in code)
                    and code == right[0]["text"]
                    and grid[0][0]["text"].casefold() == first[0][0]["text"].casefold()
                    == second[0][0]["text"].casefold()):
                add_cell(left[0], right[0], anchor_h)
            continue
        if (row[0]["text"] != left[0]["text"]
                and left[0]["text"] == right[0]["text"]
                and _same_code_skeleton(row[0]["text"], left[0]["text"])
                and grid[0][0]["text"].casefold() == first[0][0]["text"].casefold()
                == second[0][0]["text"].casefold()):
            row[0]["text"] = left[0]["text"]
        if not (row[0]["text"] == left[0]["text"] == right[0]["text"]):
            continue
        for i in range(1, len(row) - 3):
            word = left[i]["text"]
            if (not _valid_text_cell(word)
                    or word != right[i]["text"]
                    or not (grid[0][i]["text"].casefold() == first[0][i]["text"].casefold()
                            == second[0][i]["text"].casefold())):
                continue
            if not row[i]["text"]:
                add_cell(left[i], right[i], anchor_h)
            elif (row[i]["text"] != word
                  and any(ord(ch) > 127 for ch in word)
                  and _strip_diacritics(row[i]["text"]).casefold() == _strip_diacritics(word).casefold()):
                row[i]["text"] = word

    if confirmed and broken:
        tax = _printed_tax(page, grid) or _printed_tax(a, first)
        _confirm_total(_printed_total(page, grid), _printed_total(a, first), _printed_total(b, second), data, tax)
    return _layout_rows(text, page["lines"])


# Marks inside the indexed text. They state what is seen on the scan and never supply a figure.
_QTY_NOT_READ = "[quantity not read]"
_QTY_DISAGREES = "[quantity and amount do not match]"
QUANTITY_MARKS = (_QTY_NOT_READ, _QTY_DISAGREES)
_FOOTER_LABELS = {"total", "totals", "subtotal", "suma", "sum", "net", "tva", "vat", "tax", "taxa"}
_FOOTER_WORDS = _FOOTER_LABELS | {"grand", "general", "de", "plata", "factura", "invoice", "amount", "due",
                                  "fara", "cu", "brut", "cota", "baza", "ron", "lei", "eur", "usd"}
_PRINTED_MONEY = re.compile(r"\d+[.,]\d{2}|\d{1,3}(?:([., ])\d{3})(?:\1\d{3})*[.,]\d{2}")
_PRINTED_COUNT = re.compile(r"\d+(?:[.,]\d{1,2})?")


def _printed_sign(text: str) -> int:
    """The sign a reading shows, or 0 without a digit. Damaged digits do not hide it."""
    text = text.strip()
    if not any(ch.isdigit() for ch in text):
        return 0
    return -1 if text.startswith((*_MINUS_PREFIXES, "(")) or text.endswith(_MINUS_PREFIXES) else 1


def _printed_number(text: str, shape: re.Pattern[str]) -> Decimal | None:
    sign, digits = _strip_sign(text.strip())
    if not shape.fullmatch(digits):
        return None
    whole, mark, cents = digits.rpartition(".") if digits.rfind(".") > digits.rfind(",") else digits.rpartition(",")
    return sign * Decimal(re.sub(r"[., ]", "", whole) + mark.replace(",", ".") + cents)


def _footer_label(text: str) -> bool:
    """Such as "Total factură", "Total (RON)" or "TVA 19%", but not an item whose name starts like one."""
    words = re.sub(r"[^\w%]+", " ", _strip_diacritics(text).casefold()).split()
    return (not _FOOTER_LABELS.isdisjoint(words)
            and all(word in _FOOTER_WORDS or re.fullmatch(r"\d+%?", word) for word in words))


def _footer_row(texts: list[str]) -> bool:
    """A total, or a line of the tax summary, which starts with its rate."""
    return any(map(_footer_label, texts)) or bool(re.fullmatch(r"\d+(?:[.,]\d+)? ?%", texts[0].strip()))


def _money_column(rows: list[list[dict]], col: int) -> bool:
    texts = [row[col]["text"] for row in rows if row[col]["text"]]
    return 2 * sum(_printed_number(t, _PRINTED_MONEY) is not None for t in texts) > len(texts)


def _has_money(cells: list[dict]) -> bool:
    return any(_printed_number(cell["text"], _PRINTED_MONEY) is not None for cell in cells)


def _quantity_column(header: list[dict], rows: list[list[dict]]) -> int | None:
    """By its heading, else the first column of whole numbers that multiply the prices beside them."""
    # Without its headings the table starts with its first row, where "buc" is a unit.
    headless = _has_money(header)
    named = [] if headless else [col for col, cell in enumerate(header) if _header_key(cell["text"]) in _QTY_HEADERS]
    if named:
        return named[0] if len(named) == 1 else None
    if headless or _is_signed_ocr_number(header[-1]["text"]):
        rows = [header, *rows]
    for col in range(1, len(header) - 1):
        if _money_column(rows, col) or _header_key(header[col]["text"]) in _DISCOUNT_HEADERS:
            return None
        read = [row[col]["text"] for row in rows if row[col]["text"]]
        if (read and all(map(_valid_qty, read)) and _money_column(rows, col + 1)
                and any(_starts_with_quantity(row[col:]) for row in rows)):
            return col
    return None


def _row_balances(qty: str, price: str, amount: str, discount: str | None) -> bool | None:
    """Whether the printed figures agree, for a discount in money or percent; None if one is damaged."""
    count = _printed_number(qty, _PRINTED_COUNT)
    each, total = (_printed_number(v, _PRINTED_MONEY) for v in (price, amount))
    if count is None or each is None or total is None:
        return None
    gross = count * each
    if gross == total:
        return True
    if discount is None:
        return False
    off = _printed_number(discount.rstrip("% "), _PRINTED_COUNT)
    if off is None or abs(off) > abs(gross):
        return None
    return (gross - abs(off) == total
            or abs(gross * (1 - abs(off) / 100) - total) <= Decimal("0.01"))


def _starts_with_quantity(cells: list[dict]) -> bool:
    """Whether the first figure times the second gives a later one, perhaps less a discount between."""
    qty, price, *rest = (cell["text"] for cell in cells[:12])
    return any(_row_balances(qty, price, amount, discount)
               for n, amount in enumerate(rest) for discount in (None, *rest[:n]))


def _quantity_marks(table: list[list[dict]]) -> dict[int, tuple[int, str]]:
    """Row number -> (column, mark) for a quantity that was not read or contradicts its row.

    Nothing is calculated for the reader. The other rows show whether amounts on this page
    follow quantity, price and discount before one row is called out for not doing so.
    """
    rows = {n: row for n, row in enumerate(table) if n and len(row) == len(table[0]) and len(row) > 1
            and not _footer_row([cell["text"] for cell in row[:-1]])}
    header = table[0]
    qty = _quantity_column(header, list(rows.values()))
    if qty is None:
        return {}
    marks = {}
    for n, row in rows.items():
        read = row[qty]["text"].strip()
        # A lone dash or stroke is what is left of a number, not the number.
        if len(read) <= 2 and not any(ch.isdigit() for ch in read):
            marks[n] = (qty, _QTY_NOT_READ)
    last = len(header) - 1
    price = next((col for col in range(qty + 1, last) if _money_column(list(rows.values()), col)), None)
    if price is None:
        return marks
    off = next((col for col in range(price + 1, last)
                if _header_key(header[col]["text"]) in _DISCOUNT_HEADERS), None)
    fits: dict[int, bool | None] = {}
    signs: dict[int, bool] = {}
    for n, row in rows.items():
        if n in marks:
            continue
        fits[n] = _row_balances(row[qty]["text"], row[price]["text"], row[last]["text"],
                                None if off is None else row[off]["text"])
        if fits[n] is False and off is None and last - price > 1:
            fits[n] = None      # a column without a known heading may explain the difference
        product = _printed_sign(row[qty]["text"]) * _printed_sign(row[price]["text"])
        if product and (printed := _printed_sign(row[last]["text"])):
            signs[n] = product == printed
    usual = sum(fit is True for fit in fits.values())
    arithmetic = usual >= 2 and usual > sum(fit is False for fit in fits.values())
    for n, fit in fits.items():
        if fit is not True and ((signs.get(n) is False and any(signs.values()))
                                or (fit is False and arithmetic)):
            marks[n] = (qty, _QTY_DISAGREES)
    return marks


def _mark_loose_rows(bands: list[list[dict]], rendered: list[str | None]) -> bool:
    """Mark a row outside any aligned table that has nothing where the quantities are.

    The quantity heading shows where that is, else two neighboring rows do. Without unique
    columns the engine's reading order stays, so the mark goes beside the gap's neighbor.
    """
    bands = [band for band in bands if len(band) >= 2 and all("right" in c for c in band)]
    # A quantity is a whole number right before a price. One of two must also multiply its price.
    counts = [next((c for c, price in pairwise(band) if _valid_qty(c["text"]) and _has_money([price])), None)
              for band in bands]
    proven = {c["index"] for band, c in zip(bands, counts, strict=True)
              if c is not None and _starts_with_quantity(band[band.index(c):])}
    marked = False
    heading: dict | None = None
    for at, band in enumerate(bands):
        named = [] if _has_money(band) else [c for c in band if _header_key(c["text"]) in _QTY_HEADERS]
        if named:
            heading = named[0] if len(named) == 1 else None
            continue
        figures = [c for c in band if _is_signed_ocr_number(c["text"])]
        if (len(figures) < 2 or not _has_money(band) or _footer_row([c["text"] for c in band])
                or any(rendered[c["index"]] is None for c in band)):
            continue
        column = [heading] if heading else []
        if not column:
            # The leftmost pair: a whole-number discount before an amount looks the same.
            near = sorted((c for n in range(max(0, at - 4), min(len(bands), at + 5))
                           if n != at and (c := counts[n]) is not None), key=lambda c: c["right"])
            column = next(([a, b] for a, b in pairwise(near) if b["right"] - a["right"] <= a["h"]
                           and not proven.isdisjoint((a["index"], b["index"]))), [])
        if not column:
            continue
        left, right = min(c["x"] for c in column), max(c["right"] for c in column)
        after = [c for c in band if c["x"] > right]
        if len(after) + sum(c["right"] < left for c in band) < len(band) or sum(c in after for c in figures) < 2:
            continue
        before = [c for c in band if c["right"] < left]
        index = (before[-1] if before else after[0])["index"]
        pair = (rendered[index], _QTY_NOT_READ) if before else (_QTY_NOT_READ, rendered[index])
        rendered[index] = " ".join(map(str, pair))
        marked = True
    return marked


def _layout_rows(original: str, lines: list[dict], tables: list[list[list[dict]]] | None = None,
                 *, marks: bool = True) -> str:
    if not isinstance(lines, list) or len(lines) < 9:
        return original
    try:
        if any(not isinstance(line["text"], str) or line["h"] <= 0 or
               ("right" in line and (not math.isfinite(line["right"]) or line["right"] <= line["x"])) or
               not all(math.isfinite(line[key]) for key in ("x", "y", "h"))
               for line in lines):
            return original
    except (KeyError, TypeError, ValueError):
        return original
    height = median(line["h"] for line in lines)
    # Preserve reading order outside a table.
    for index, line in enumerate(lines):
        line["index"] = index
    bands: list[list[dict]] = []
    for line in sorted(lines, key=lambda cell: cell["y"]):
        if not bands:
            bands.append([line])
            continue
        cur = bands[-1]
        dy_first = line["y"] - cur[0]["y"]
        gradual_skew = (
            len(cur) >= 2
            and dy_first <= height * 0.95
            and line["y"] - cur[-1]["y"] <= height * 0.35
            and "right" in line
            and all("right" in c and (line["right"] < c["x"] or line["x"] > c["right"]) for c in cur)
        )
        if dy_first > height * 0.75 and not gradual_skew:
            bands.append([])
        bands[-1].append(line)

    for b_idx, band in enumerate(bands):
        band.sort(key=lambda cell: cell["x"])
        if len(band) >= 2:
            merged_band: list[dict] = []
            c_idx = 0
            while c_idx < len(band):
                cur_cell = band[c_idx]
                nxt_cell = band[c_idx + 1] if c_idx + 1 < len(band) else None
                if (nxt_cell is not None
                        and cur_cell["text"].strip() in _MINUS_PREFIXES
                        and _OCR_NUMBER.fullmatch(nxt_cell["text"].strip())
                        and "right" in cur_cell and "right" in nxt_cell
                        and 0 <= nxt_cell["x"] - cur_cell["right"] <= height * 0.6
                        and bool(cur_cell.get("recovered")) == bool(nxt_cell.get("recovered"))):
                    merged_band.append({
                        **nxt_cell,
                        "x": cur_cell["x"],
                        "text": cur_cell["text"].strip() + nxt_cell["text"].strip(),
                        "extra_indices": [*cur_cell.get("extra_indices", ()), cur_cell["index"]],
                    })
                    c_idx += 2
                    continue
                merged_band.append(cur_cell)
                c_idx += 1
            bands[b_idx] = merged_band

    # Wrapped continuation lines must fit beneath an interior text cell and stay closer
    # to their chain than to the following band. Only consume them once aligned.
    wraps: dict[int, list[dict]] = {}
    idx = 0
    while idx < len(bands):
        row = bands[idx]
        if len(row) < 4 or sum(_is_signed_ocr_number(c["text"]) for c in row) < 2:
            idx += 1
            continue
        nxt_idx = idx + 1
        if nxt_idx < len(bands) and len(bands[nxt_idx]) == 1:
            first_tail = bands[nxt_idx][0]
            if ("right" in first_tail and not first_tail.get("recovered")
                    and any(c.isalpha() for c in first_tail["text"])):
                matched_chain = False
                for cell, following in pairwise(row[1:]):
                    first_gap = first_tail["y"] - cell["y"]
                    if not (height < first_gap <= height * 2.25
                            and abs(cell["x"] - first_tail["x"]) <= height / 2
                            and first_tail["right"] < following["x"]
                            and any(c.isalpha() for c in cell["text"])):
                        continue
                    chain = [first_tail]
                    scan = nxt_idx + 1
                    while scan < len(bands) and len(bands[scan]) == 1 and len(chain) < 4:
                        cand = bands[scan][0]
                        step = cand["y"] - chain[-1]["y"]
                        if ("right" not in cand or cand.get("recovered")
                                or not any(c.isalpha() for c in cand["text"])
                                or not (height < step <= height * 2.25)
                                or abs(cell["x"] - cand["x"]) > height / 2
                                or cand["right"] >= following["x"]):
                            break
                        chain.append(cand)
                        scan += 1
                    max_step = max([
                        chain[0]["y"] - cell["y"],
                        *(b["y"] - a["y"] for a, b in pairwise(chain)),
                    ])
                    if scan == len(bands) or bands[scan][0]["y"] - chain[-1]["y"] > max_step:
                        wraps[cell["index"]] = chain
                        idx = scan
                        matched_chain = True
                        break
                if matched_chain:
                    continue
        idx += 1
    tails = {tail["index"] for seq in wraps.values() for tail in seq}

    def table_band(index: int) -> bool:
        band = bands[index]
        if len(band) >= 3 or band[0]["index"] in tails:
            return True
        if len(band) == 2 and index > 0:
            prev = bands[index - 1]
            return (
                len(prev) >= 3
                and 0 < band[0]["y"] - prev[0]["y"] <= height * 2.5
                and not _footer_row([c["text"] for c in band])
                and not _is_signed_ocr_number(band[0]["text"])
                and _valid_qty(band[1]["text"])
                and "right" in band[0]
                and "right" in band[1]
                and band[1]["x"] - band[0]["right"] > height * 2
            )
        # A single group heading can separate the header or rows of the same table.
        if len(band) != 1 or index == 0 or index == len(bands) - 1:
            return False
        prev, nxt = bands[index - 1], bands[index + 1]
        if (len(prev) < 3 or len(nxt) < 3
                or abs(prev[0]["y"] - band[0]["y"]) > height * 4.5
                or abs(nxt[0]["y"] - band[0]["y"]) > height * 4.5
                or _footer_row([band[0]["text"]])
                or _footer_row([c["text"] for c in nxt])):
            return False
        prev_rows: list[list[dict]] = []
        scan_back = index - 1
        while scan_back >= 0 and (len(bands[scan_back]) >= 3 or len(bands[scan_back]) == 1):
            if len(bands[scan_back]) >= 3:
                prev_rows.append(bands[scan_back])
            scan_back -= 1
        max_width = max(len(r) for r in prev_rows)
        if len(nxt) < max(3, max_width - 1):
            return False
        if any(_has_money(r) for r in prev_rows) and not _has_money(nxt):
            return False
        left_anchors = [r[0]["x"] for r in prev_rows]
        return (
            any(abs(ax - band[0]["x"]) <= height for ax in left_anchors)
            and band[0]["x"] <= nxt[0]["x"] + height
        )

    rendered: list[str | None] = [line["text"] for line in lines]
    recovered = {line["index"] for line in lines if line.get("recovered")}

    def render(rows: list[list[dict]]) -> bool:
        pending = {row[0]["index"] for row in rows if row[0]["index"] in tails}
        if pending:
            rows = [row for row in rows if row[0]["index"] not in pending]
        if len(rows) < 3:
            return False
        tops = [row[0]["y"] for row in rows]
        if median(b - a for a, b in pairwise(tops)) < height * 1.25:
            return False
        table = _aligned_numeric_table(rows, height * 1.5)
        if table is None:
            trimmed = list(rows)
            while len(trimmed) > 3 and _footer_row([c["text"] for c in trimmed[-1]]):
                trimmed.pop()
            if len(trimmed) != len(rows):
                rows = trimmed
                tops = [row[0]["y"] for row in rows]
                if median(b - a for a, b in pairwise(tops)) < height * 1.25:
                    return False
                table = _aligned_numeric_table(rows, height * 1.5)
        if table is None:
            return False
        positions = [
            idx
            for row in rows
            for cell in row
            for idx in (cell["index"], *cell.get("extra_indices", ()))
        ]
        if pending:
            # A lone trailing annotation or a continuation in a different column is ambiguous.
            joined = [(row, col, wraps[cell["index"]]) for row in table
                      for col, cell in enumerate(row) if cell.get("index") in wraps]
            single_interior_wrap = len(joined) == 1 and joined[0][0] is not table[-1]
            if ((len(joined) < 2 and not single_interior_wrap)
                    or {t["index"] for _, _, seq in joined for t in seq} != pending
                    or len({col for _, col, _ in joined}) != 1
                    or joined[0][0] is table[0]):
                return False
            for row, col, seq in joined:
                row[col] = {**row[col], "text": " ".join([row[col]["text"], *(t["text"] for t in seq)])}
                positions.extend(t["index"] for t in seq)
        # Both Tesseract retries can recover a lost quantity heading together
        # with its integer column. Other new headings remain untrusted.
        qty = -4 if _discount_column(table[0]) else -3
        if (recovered and len(table[0]) >= 4
                and _header_key(table[0][qty]["text"]) in _QTY_HEADERS):
            heading = table[0][qty]
            for row in table[1:]:
                if len(row) == 1 or not (heading.get("recovered") or any(c.get("recovered") for c in row[qty:])):
                    continue
                discount = row[-2]["text"] if qty == -4 else None
                if not _matches_line_amount(row[qty]["text"], row[qty + 1]["text"], row[-1]["text"], discount):
                    return False
            recovered.discard(heading["index"])
        # Only accept newly recovered words inside aligned data rows.
        recovered.difference_update(
            idx
            for row in rows[1:] if len(row) > 1
            for cell in row
            for idx in (cell["index"], *cell.get("extra_indices", ()))
        )
        code_repairs = _repaired_zero_one_codes(table)
        for index in positions:
            rendered[index] = None
        if tables is not None:
            tables.append(table)
        # Show gaps explicitly so a missing value cannot shift its neighbors under another heading.
        sparse = any(1 < len(row) < len(rows[0]) for row in rows)
        values = [[cell["text"] for cell in row] for row in table]
        for row_idx, repaired_code in code_repairs.items():
            values[row_idx][0] = repaired_code
        for n, (col, mark) in (_quantity_marks(table) if marks else {}).items():
            values[n][col] = f"{values[n][col]} {mark}".strip()
        rendered[min(positions)] = "\n".join(
            _row_line([_table_cell(value) for value in row]) if sparse and len(row) > 1 else " ".join(row)
            for row in values
        )
        return True

    for candidate, consecutive in groupby(range(len(bands)), key=table_band):
        if not candidate:
            continue
        rows = [bands[i] for i in consecutive]
        if not render(rows) and any(len(row) == 1 for row in rows):
            # A heading between incompatible layouts separates two independent tables.
            for wide, part in groupby(rows, key=lambda row: len(row) >= 2):
                if wide:
                    render(list(part))

    if recovered:
        return original
    marked = marks and _mark_loose_rows(bands, rendered)
    if None not in rendered and not marked:
        return original
    return "\n".join(text for text in rendered if text is not None)


def _winrt_bcp47_candidates(raw_lang: str) -> str:
    """Order WinRT OCR BCP-47 candidates so specific packs (e.g. ro-RO in eng+ron) try before en-US."""
    spec = raw_lang.strip() or "eng+ron"
    seen: list[str] = []
    for part in re.split(r"[+,;\s]+", spec):
        code = part.strip()
        if not code:
            continue
        mapped = TESS_TO_BCP47.get(code.lower(), code if "-" in code else "")
        if mapped and mapped not in seen:
            seen.append(mapped)
    specific = [tag for tag in seen if not tag.lower().startswith("en")]
    english = [tag for tag in seen if tag.lower().startswith("en")]
    return ",".join([*specific, *english])


def _winrt_ocr_engine() -> Callable[[bytes, int, float], str] | None:
    """Zero-dependency Windows 10/11 built-in WinRT PDF + OCR fallback inside the owned Job."""
    if sys.platform != "win32":
        return None
    sysroot = Path(env_str("SYSTEMROOT") or r"C:\Windows")
    ps_exe = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps_exe.is_file():
        return None
    raw_lang = env_str("NERVA_WORKSPACE_OCR_LANG") or "eng+ron"
    bcp47 = _winrt_bcp47_candidates(raw_lang)
    # One engine serves the document. Limit optional work across pages as well as per page.
    retry_seconds = 10.0

    def read(data: bytes, index: int, seconds: float) -> str:
        from agents.core.workspace.win_job_process import in_owned_child

        if not in_owned_child():
            raise RuntimeError("Windows WinRT OCR requires an owned Job child")
        if seconds <= 0:
            raise TimeoutError("OCR render exhausted the page budget")
        with tempfile.TemporaryDirectory(prefix="nerva-winrt-ocr-") as work_dir:
            work = Path(work_dir)
            pdf_file = work / "page_source.pdf"
            ps_file = work / "winrt_ocr.ps1"
            pdf_file.write_bytes(data)
            ps_file.write_text(_WINRT_OCR_PS1, encoding="utf-8")
            deadline = time.monotonic() + seconds

            def recognize(scale: float, budget: float) -> str:
                try:
                    proc = subprocess.run(  # nosec B603
                        [
                            str(ps_exe),
                            "-NoProfile",
                            "-NonInteractive",
                            "-ExecutionPolicy",
                            "Bypass",
                            "-File",
                            str(ps_file),
                            str(pdf_file),
                            str(int(index)),
                            f"{scale:g}",
                            bcp47,
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=budget,
                        check=False,
                        shell=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise TimeoutError("OCR page exhausted the page budget") from exc
                if proc.returncode != 0:
                    detail = (proc.stderr or "").strip()[:200]
                    raise RuntimeError(f"WinRT OCR failed (rc={proc.returncode}): {detail}")
                return proc.stdout

            def retry(scale: float) -> str:
                nonlocal retry_seconds
                start = time.monotonic()
                budget = min(retry_seconds, (deadline - start) / 2)
                if budget < 0.5:
                    raise TimeoutError("No time for another WinRT reading")
                try:
                    return recognize(scale, budget)
                finally:
                    retry_seconds -= time.monotonic() - start

            return _normalize_romanian_ocr(
                _winrt_row_text(recognize(OCR_RENDER_SCALE, seconds), retry),
                raw_lang,
            )

    return read


def _same_ocr_columns(lines: list[str], width: int, candidate: str) -> bool:
    """Reconstruct the first reading column by column, including headers and surrounding prose."""
    headings = [a for a, b in pairwise(lines)
                if not _OCR_NUMBER.fullmatch(a) and _OCR_NUMBER.fullmatch(b)]
    if len(headings) != width:
        return False
    header: list[str] = []
    rows: list[list[str]] = []
    first_column = []
    for line in candidate.splitlines():
        words = line.split()
        if not words:
            continue
        if len(words) > width and words[-width:] == headings:
            if header or rows:
                return False
            header = words
        elif len(words) > width and all(_OCR_NUMBER.fullmatch(word) for word in words[-width:]):
            rows.append(words)
        else:
            first_column.append(line.strip())
            continue
        first_column.append(words[0])
    if not header or not rows:
        return False

    numeric: list[str] = []
    for i, heading in enumerate(headings, -width):
        numeric.append(heading)
        numeric.extend(row[i] for row in rows)

    def reproduces(extra: list[str]) -> bool:
        # The original can place the remaining columns before or after the footer.
        tail = extra + numeric
        if tail[0] not in lines:
            return False
        start = lines.index(tail[0])
        return lines == first_column[:start] + tail + first_column[start:]

    # An optional text column can have gaps. A whole quantity column can also
    # be missing from the first reading, with or without its heading.
    for recovered in (0, 1):
        fields = len(header) - width - recovered
        if fields not in (1, 2):
            continue
        labels = [row[:-(width + recovered)] for row in rows]
        if any(not 1 <= len(label) <= fields for label in labels):
            continue
        extra = []
        if fields == 2:
            extra = [header[1]] + [label[1] for label in labels if len(label) == 2]
        if not recovered:
            if reproduces(extra):
                return True
            continue
        if not header[fields].isalpha() or not all(_OCR_NUMBER.fullmatch(row[-width - 1]) for row in rows):
            continue
        if reproduces(extra + [header[fields]]) or reproduces(extra):
            return True
    return False


def _ocr_words(tsv: str) -> list[dict]:
    """Read Tesseract level-five word boxes, keeping the engine's line identifiers."""
    words = []
    if len(tsv) > 1_000_000:
        raise ValueError("oversized OCR layout")
    for record in tsv.splitlines():
        if not record.startswith("5\t"):
            continue
        fields = record.split("\t", 11)
        x, y, width, height = map(int, fields[6:10])
        if len(fields) != 12 or min(x, y) < 0 or min(width, height) <= 0 or len(words) >= 2048:
            raise ValueError("invalid or oversized OCR layout")
        words.append({"text": fields[11], "x": x, "right": x + width, "y": y, "h": height,
                      "line": fields[1:5], "recovered": True})
    return words


_ROMANIAN_COMMAS = str.maketrans("ŞşŢţ", "ȘșȚț")


def _same_word_box(a: dict, b: dict) -> bool:
    return all(abs(a[k] - b[k]) <= min(a["h"], b["h"]) / 2 for k in ("x", "right", "y"))


def _invoice_rows(text: str, first: str, retry: str, confirmation: str) -> str:
    """Require agreement on new cells and keep the spelling of every original word."""
    before, after, check = map(_ocr_words, (first, retry, confirmation))
    if len(after) != len(check) or any(
        a["text"] != b["text"] or not _same_word_box(a, b) for a, b in zip(after, check, strict=True)
    ):
        return text
    if [word["text"] for word in before] != text.split():
        return text
    by_text: dict[str, list[dict]] = {}
    for word in after:
        matches = by_text.setdefault(word["text"].translate(_ROMANIAN_COMMAS), [])
        if len(matches) >= 32:  # Bound the positional comparisons on highly repetitive scans.
            return text
        matches.append(word)
    for old in before:
        matches = by_text.get(old["text"].translate(_ROMANIAN_COMMAS), [])
        nearby = [word for word in matches if _same_word_box(word, old)]
        if len(nearby) != 1 or not nearby[0]["recovered"]:
            return text
        nearby[0]["text"] = old["text"]
        nearby[0]["recovered"] = False

    lines = []
    for _, group in groupby(after, key=lambda word: word["line"]):
        # A normal word space belongs inside a cell. Larger gaps can separate columns.
        cells: list[dict] = []
        for word in group:
            if cells and word["x"] - cells[-1]["right"] < min(word["h"], cells[-1]["h"]):
                # A retry may fill a missing cell, never extend an existing amount or label.
                if word["x"] < cells[-1]["right"] or word["recovered"] != cells[-1]["recovered"]:
                    return text
                sep = "" if cells[-1]["text"] in _MINUS_PREFIXES and word["text"][:1].isdigit() else " "
                cells[-1]["text"] += sep + word["text"]
                cells[-1]["right"] = word["right"]
            else:
                cells.append(word)
        if len(cells) == 2:
            # Preserve prose and the label and amount on a separate total line.
            if any(cell["recovered"] for cell in cells):
                return text
            cells[0]["text"] += " " + cells[1]["text"]
            cells.pop()
        lines.extend(cells)
    return _layout_rows(text, lines, marks=False)     # the marks are the Windows reader's


def _invoice_column_counts(counts: list[int]) -> bool:
    # A partial first column can hold quantities. The amount column also holds the total.
    return (len(counts) >= 2 and counts[-2] >= 2 and counts[-1] == counts[-2] + 1
            and counts[0] <= counts[-2] and all(n == counts[-2] for n in counts[1:-1]))


def _retry_ocr_columns(text: str, recognize: Callable[..., str], image: object,
                       lang: str, deadline: float, boxes: Callable[..., str] | None = None) -> str:
    """Try Tesseract's single-column layout only for repeated, detached numeric columns."""
    if not text or len(text) > 1_000_000:
        return text
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    def counts(signed: bool) -> list[int]:
        seq = lines
        if signed:
            folded: list[str] = []
            idx = 0
            while idx < len(lines):
                if (lines[idx] in _MINUS_PREFIXES
                        and idx + 1 < len(lines)
                        and _OCR_NUMBER.fullmatch(lines[idx + 1])):
                    folded.append(lines[idx] + lines[idx + 1])
                    idx += 2
                    continue
                folded.append(lines[idx])
                idx += 1
            seq = folded

        def numeric(line: str) -> bool:
            candidate = _strip_sign(line)[1] if signed else line
            return bool(_OCR_NUMBER.fullmatch(candidate))

        return [sum(1 for _ in group) for number, group in groupby(seq, key=numeric) if number]

    columns = counts(False)
    invoice = _invoice_column_counts(columns)
    if not invoice and boxes is not None and any(line.startswith((*_MINUS_PREFIXES, "(")) for line in lines):
        # A return can split the amount column. Only the two agreeing box reads may recover it.
        invoice = _invoice_column_counts(counts(True))
    if not invoice and (len(columns) < 2 or columns[0] < 2 or len(set(columns)) != 1):
        return text

    # Leave half of the remaining page budget for cleanup and returning the original.
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return text
    try:
        if invoice:
            if boxes is None:
                return text
            layouts = []
            for config in ("", "--psm 4", "--psm 6"):
                left = deadline - time.monotonic()
                if left < 0.5:
                    return text
                layouts.append(boxes(image, lang=lang, config=config, timeout=left / 2))
            if deadline - time.monotonic() < 0.25:
                return text
            return _invoice_rows(text, *layouts)
        candidate = recognize(image, lang=lang, config="--psm 4", timeout=remaining / 2)
    except (OSError, RuntimeError, ValueError):
        return text

    return candidate if _same_ocr_columns(lines, len(columns), candidate) else text


def _is_romanian_ocr_lang(lang: str) -> bool:
    tokens = {part.strip().lower() for part in (lang or "").split("+") if part.strip()}
    if not (tokens & {"ron", "ro", "ro-ro"}):
        return False
    return not bool(tokens & {"tur", "tr", "tr-tr"})


def _normalize_romanian_ocr(text: str, lang: str) -> str:
    """Canonicalize legacy Romanian cedillas (Ş/ş/Ţ/ţ) to comma-below (Ș/ș/Ț/ț) when OCR runs in Romanian."""
    if text and _is_romanian_ocr_lang(lang):
        return text.translate(_ROMANIAN_COMMAS)
    return text


def _ocr_engine() -> Callable[[bytes, int, float], str] | None:
    """Load the optional local renderer and engine only inside the extraction child."""
    try:
        import pypdfium2
        import pytesseract
    except ImportError:
        return _winrt_ocr_engine()
    command = getattr(getattr(pytesseract, "pytesseract", None), "tesseract_cmd", "tesseract")
    if shutil.which(command) is None:
        return _winrt_ocr_engine()
    lang = env_str("NERVA_WORKSPACE_OCR_LANG").strip() or "eng"

    def read(data: bytes, index: int, seconds: float) -> str:
        started = time.monotonic()
        document = None
        try:
            with _ocr_render_limit(seconds):
                document = pypdfium2.PdfDocument(data)
                image = document[index].render(scale=OCR_RENDER_SCALE).to_pil()
            remaining = seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("OCR render exhausted the page budget")
            # pytesseract passes this float to subprocess timeout. Never round a
            # tiny remaining deadline up to a whole second.
            text = pytesseract.image_to_string(image, lang=lang, timeout=remaining)
            resolved = _retry_ocr_columns(text, pytesseract.image_to_string, image, lang, started + seconds,
                                          getattr(pytesseract, "image_to_data", None))
            return _normalize_romanian_ocr(resolved, lang)
        finally:
            if document is not None:
                document.close()

    return read


def _ocr_pdf(data: bytes, count: int, guard: _Guard, *,
             progress: Callable[[str, int, float, int], None] | None = None,
             existing_pages: Sequence[str] | None = None,
             missing_indices: Sequence[int] | None = None) -> Extracted | None:
    """OCR scanned pages (all pages or missing pages of a mixed PDF); never omit a page."""
    if sys.platform == "win32":
        # Ordinary/synchronous Windows extraction cannot claim ownership from
        # a flag. Only the verified Job child enters this private scope.
        from agents.core.workspace.win_job_process import in_owned_child

        if not in_owned_child():
            return None
    if not (env_flag("NERVA_WORKSPACE_OCR", False)
            and env_flag("NERVA_WORKSPACE_KILLABLE_EXTRACTION", False)):
        return None
    # A native renderer requires a deadline enforced outside this process.
    if progress is None:
        return None
    engine = _ocr_engine()
    if engine is None:
        logger.info("OCR requested but no local engine is installed")
        return None
    targets = tuple(range(count)) if missing_indices is None else tuple(missing_indices)
    if len(targets) > MAX_OCR_PAGES:
        raise ExtractionError("too_many_pages", f"{len(targets)} pages exceed the OCR cap",
                              page_count=count)
    ocr_by_index: dict[int, str] = {}
    for index in targets:
        guard.tick()
        left = guard.remaining()
        seconds = OCR_PAGE_TIMEOUT_SECONDS if left is None else min(OCR_PAGE_TIMEOUT_SECONDS, left)
        if seconds <= 0:
            raise ExtractionError("timeout", "OCR document deadline", page_count=count)
        started = time.monotonic()
        progress("page_start", index + 1, started + seconds, count)
        try:
            raw = engine(data, index, seconds)
        except MemoryError:
            raise
        except TimeoutError as exc:
            raise ExtractionError("timeout", "OCR page deadline", page_count=count) from exc
        except Exception as exc:
            raise ExtractionError("invalid_file", f"OCR page failed ({type(exc).__name__})",
                                  page_count=count) from exc
        if time.monotonic() - started > seconds:
            raise ExtractionError("timeout", "OCR page deadline", page_count=count)
        progress("page_done", index + 1, started + seconds, count)
        guard.tick()
        text = clean_text(raw or "")
        guard.spend(len(text))
        if not _HAS_WORD.search(text):
            if ocr_by_index or existing_pages is not None:
                raise ExtractionError("no_text", "OCR did not cover every page",
                                      page_count=count)
            ocr_by_index[index] = ""
        else:
            ocr_by_index[index] = text
    if any(not _HAS_WORD.search(text) for text in ocr_by_index.values()):
        raise ExtractionError("no_text", "OCR did not cover every page", page_count=count)
    segments: list[Segment] = []
    for index in range(count):
        if index in ocr_by_index:
            segments.append(Segment(index + 1, ocr_by_index[index]))
        elif existing_pages is not None and existing_pages[index]:
            segments.append(Segment(index + 1, existing_pages[index]))
    return Extracted(tuple(segments), page_count=count, limits=("ocr",))


# ── Office Open XML packages ─────────────────────────────────────────────────────────

def _local(tag: object) -> str:
    """``{namespace}name`` → ``name``: transitional and strict OOXML read the same."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(node: _XmlNode, name: str) -> Iterator[_XmlNode]:
    return (child for child in node if _local(child.tag) == name)


def _first(node: _XmlNode, name: str) -> _XmlNode | None:
    return next(_children(node, name), None)


def _attr(node: _XmlNode, name: str) -> str | None:
    """The attribute whose local name is *name*, whatever its namespace."""
    for key, value in node.items():
        if _local(key) == name:
            return value
    return None


def _resolve_target(source: str, target: str) -> str | None:
    """A relationship target as a package part name, or ``None`` when it escapes."""
    joined = target.lstrip("/") if target.startswith("/") else posixpath.join(
        posixpath.dirname(source), target)
    normalized = posixpath.normpath(joined)
    if normalized in (".", "..") or normalized.startswith("../"):
        return None
    return normalized


def _too_many_nodes(name: str) -> ExtractionError:
    return ExtractionError("too_much_text", f"{name} holds more than {MAX_XML_NODES} elements")


def _parse_events(path: Path, name: str, guard: _Guard) -> Iterator[tuple[str, _XmlNode]]:
    """``("start" | "end", element)`` for the XML part at *path*, read incrementally.

    DTDs are refused, nesting beyond :data:`MAX_XML_DEPTH` is ``invalid_file`` and the
    deadline is checked every few thousand elements, so neither memory nor time grows
    unchecked inside a single part.
    """
    depth = 0
    started = 0
    try:
        with path.open("rb") as handle:
            for event, node in iterparse(handle, events=("start", "end"), forbid_dtd=True):
                if event == "start":
                    depth += 1
                    started += 1
                    if depth > MAX_XML_DEPTH:
                        raise ExtractionError("invalid_file", f"{name} nests too deeply")
                    if started % _TICK_EVERY_NODES == 0:
                        guard.tick()
                else:
                    depth -= 1
                yield event, node
    except (ParseError, DefusedXmlException) as exc:
        raise ExtractionError("invalid_file",
                              f"unreadable XML in {name} ({type(exc).__name__})") from exc


class _Package:
    """An unpacked OOXML package: case-insensitive part lookup, relationships and bounded
    XML reading (whole small parts, or large parts block by block)."""

    def __init__(self, root: Path, members: list[tuple[str, ...]], guard: _Guard) -> None:
        self._parts = {"/".join(parts).lower(): root.joinpath(*parts) for parts in members}
        self._guard = guard

    def has(self, name: str) -> bool:
        return name.lower() in self._parts

    def _path(self, name: str) -> Path:
        path = self._parts.get(name.lower())
        if path is None:
            raise ExtractionError("invalid_file", f"the package has no {name}")
        return path

    def xml(self, name: str) -> _XmlNode:
        """A small part (workbook, styles, relationships) as one tree."""
        root: _XmlNode | None = None
        nodes = 0
        for event, node in _parse_events(self._path(name), name, self._guard):
            if event == "start":
                root = node if root is None else root
                nodes += 1
                if nodes > MAX_XML_NODES:
                    raise _too_many_nodes(name)
        if root is None:
            raise ExtractionError("invalid_file", f"{name} is empty")
        return root

    def blocks(self, name: str, blocks: frozenset[str], marks: frozenset[str] = frozenset(),
               ) -> Iterator[tuple[_XmlNode, tuple[_XmlNode, ...]]]:
        """Each complete *blocks* element of a large part, and the end of each *marks*
        element, in document order, with its open ancestors (outermost first).

        Whatever has been read and is not part of a block still open is dropped from
        the tree at once, so memory holds one block — at most :data:`MAX_XML_NODES`
        elements — however large the part is. A block inside a block is part of the
        outer one. A *marks* element arrives empty (its children were dropped) but with
        its attributes, after everything inside it.
        """
        stack: list[_XmlNode] = []
        block: _XmlNode | None = None
        nodes = 0
        for event, node in _parse_events(self._path(name), name, self._guard):
            if event == "start":
                if block is not None:
                    nodes += 1
                    if nodes > MAX_XML_NODES:
                        raise _too_many_nodes(name)
                elif _local(node.tag) in blocks:
                    block, nodes = node, 1
                stack.append(node)
                continue
            stack.pop()
            if node is block:
                block = None
                yield node, tuple(stack)
            elif block is None and _local(node.tag) in marks:
                yield node, tuple(stack)
            if block is None and stack:
                stack[-1].remove(node)

    def relationships(self, source: str) -> list[tuple[str, str, str]]:
        """``(id, type, part)`` for each internal relationship of *source* ('' = package)."""
        folder, base = posixpath.split(source)
        rels_name = posixpath.join(folder, "_rels", f"{base}.rels")
        if not self.has(rels_name):
            return []
        found = []
        for rel in self.xml(rels_name):
            if _local(rel.tag) != "Relationship" or rel.get("TargetMode") == "External":
                continue
            part = _resolve_target(source, rel.get("Target") or "")
            if part:
                found.append((rel.get("Id") or "", (rel.get("Type") or "").rsplit("/", 1)[-1],
                              part))
        return found

    def main_part(self, default: str) -> str:
        """The package's main document part (``officeDocument`` relationship)."""
        for _rel_id, rel_type, part in self.relationships(""):
            if rel_type == "officeDocument" and self.has(part):
                return part
        return default


@contextmanager
def _ooxml_package(data: bytes, guard: _Guard) -> Iterator[_Package]:
    """Unpack *data* into a private temporary directory through ``archive_safe``."""
    with tempfile.TemporaryDirectory(prefix="nerva-ws-") as tmp:
        dest = Path(tmp) / "package"
        try:
            members = extract_zip_bytes(data, dest, limits=OOXML_LIMITS)
        except ArchiveRejected as exc:
            raise ExtractionError("invalid_file", f"the archive was refused ({exc})") from exc
        package = _Package(dest, members, guard)
        if not package.has("[Content_Types].xml"):
            raise ExtractionError("invalid_file", "not an Office Open XML package")
        yield package


# ── DOCX ─────────────────────────────────────────────────────────────────────────────

# Elements that only wrap block content (content controls, custom XML, tracked inserts).
_DOCX_WRAPPERS = frozenset({"sdt", "sdtContent", "customXml", "ins", "smartTag"})
# Run/paragraph subtrees that hold no visible text: properties (tab-stop definitions
# would read as tabs), tracked deletions and field instructions.
_DOCX_SKIPPED = frozenset({"pPr", "rPr", "del", "moveFrom", "instrText", "sdtPr", "sdtEndPr"})


def _collect_runs(node: _XmlNode, parts: list[str]) -> None:
    for child in node:
        name = _local(child.tag)
        if name in _DOCX_SKIPPED:
            continue
        if name == "t":
            parts.append(child.text or "")
        elif name == "tab":
            parts.append("\t")
        elif name in ("br", "cr"):
            parts.append("\n")
        elif name == "noBreakHyphen":
            parts.append("-")
        else:
            _collect_runs(child, parts)


def _paragraph_text(paragraph: _XmlNode) -> str:
    parts: list[str] = []
    _collect_runs(paragraph, parts)
    return "".join(parts)


def _blocks(parent: _XmlNode, name: str) -> Iterator[_XmlNode]:
    """Direct *name* children of *parent*, looking through wrapper elements."""
    for child in parent:
        local = _local(child.tag)
        if local == name:
            yield child
        elif local in _DOCX_WRAPPERS:
            yield from _blocks(child, name)


def _cell_texts(container: _XmlNode) -> Iterator[str]:
    """The paragraphs of a table cell in order; a nested table reads as its cells' text."""
    for child in container:
        name = _local(child.tag)
        if name == "p":
            yield _paragraph_text(child)
        elif name == "tbl":
            for row in _blocks(child, "tr"):
                for cell in _blocks(row, "tc"):
                    yield from _cell_texts(cell)
        elif name in _DOCX_WRAPPERS:
            yield from _cell_texts(child)


def _grid_span(cell: _XmlNode) -> int:
    props = _first(cell, "tcPr")
    span = _first(props, "gridSpan") if props is not None else None
    raw = _attr(span, "val") if span is not None else None
    try:
        return max(1, min(int(raw or "1"), 64))
    except ValueError:
        return 1


def _docx_table(table: _XmlNode) -> str:
    rows: list[list[str]] = []
    for row in _blocks(table, "tr"):
        cells: list[str] = []
        for cell in _blocks(row, "tc"):
            cells.append(" ".join(text.strip() for text in _cell_texts(cell) if text.strip()))
            cells.extend([""] * (_grid_span(cell) - 1))
        rows.append(cells)
    return markdown_table(rows)


_DOCX_BLOCKS = frozenset({"p", "tbl"})
_DOCX_BODY = frozenset({"body"})


def _in_body(ancestors: Sequence[_XmlNode]) -> bool:
    """True for a block of ``document/body``, directly or inside wrapper elements only."""
    return (len(ancestors) >= 2 and _local(ancestors[1].tag) == "body"
            and all(_local(node.tag) in _DOCX_WRAPPERS for node in ancestors[2:]))


def _docx(data: bytes, guard: _Guard) -> Extracted:
    """Body paragraphs and tables in document order, read one block at a time."""
    blocks: list[str] = []
    has_body = False
    with _ooxml_package(data, guard) as package:
        part = package.main_part("word/document.xml")
        for node, ancestors in package.blocks(part, _DOCX_BLOCKS, _DOCX_BODY):
            name = _local(node.tag)
            if name == "body":
                has_body = has_body or len(ancestors) == 1
                continue
            if not _in_body(ancestors):
                continue
            text = _paragraph_text(node) if name == "p" else _docx_table(node)
            if text.strip():
                guard.spend(len(text))
                blocks.append(text)
    if not has_body:
        raise ExtractionError("invalid_file", "the document has no body")
    return Extracted(_single(clean_text("\n\n".join(blocks))), page_count=None)


# ── XLSX ─────────────────────────────────────────────────────────────────────────────

_XLSX_TEXT_ESCAPE = re.compile(
    r"_x(d[89ab][0-9a-f]{2})__x(d[cdef][0-9a-f]{2})_|_x([0-9a-f]{4})_",
    re.IGNORECASE,
)


def _xlsx_string(text: str) -> str:
    """Decode SpreadsheetML escapes once; an escaped underscore may form literal ``_xHHHH_``."""
    def replace(match: re.Match[str]) -> str:
        if match.group(3) is not None:
            return chr(int(match.group(3), 16))
        first = int(match.group(1), 16)
        second = int(match.group(2), 16)
        return chr(0x10000 + (first - 0xD800) * 0x400 + second - 0xDC00)

    return _XLSX_TEXT_ESCAPE.sub(replace, text)


def _rich_text(node: _XmlNode) -> str:
    """Text of a shared-string ``si`` or an inline ``is`` (plain or rich runs; no phonetics)."""
    parts: list[str] = []
    for child in node:
        name = _local(child.tag)
        if name == "t":
            parts.append(_xlsx_string(child.text or ""))
        elif name == "r":
            parts.extend(_xlsx_string(run.text or "") for run in _children(child, "t"))
    return "".join(parts)


_SHARED_ITEM = frozenset({"si"})


def _shared_strings(package: _Package, rels: list[tuple[str, str, str]]) -> list[str]:
    """The shared-string table, read one item at a time.

    It gets a text budget of its own (each item costs at least one character), so a
    table of millions of empty items cannot fill memory before any cell is read.
    """
    part = next((p for _i, kind, p in rels if kind == "sharedStrings"), "xl/sharedStrings.xml")
    if not package.has(part):
        return []
    strings: list[str] = []
    budget = MAX_TEXT_CHARS
    for item, ancestors in package.blocks(part, _SHARED_ITEM):
        if len(ancestors) != 1:  # only the table's own items (sst/si) count
            continue
        text = _rich_text(item)
        budget -= len(text) + 1
        if budget < 0:
            raise ExtractionError("too_much_text", "the shared strings hold too much text")
        strings.append(text)
    return strings


def _classify_format(code: str) -> str:
    """'date' | 'datetime' | 'time' | 'percent' | '' for a custom number format code."""
    bare = _FORMAT_LITERALS.sub("", code.split(";", 1)[0]).lower()
    if "%" in bare:
        return "percent"
    has_date = any(ch in bare for ch in "dy")
    has_time = any(ch in bare for ch in "hs")
    if "m" in bare and not has_time:
        has_date = True  # "m" next to d/y or alone is a month; next to h/s it is minutes
    if has_date and has_time:
        return "datetime"
    if has_date:
        return "date"
    return "time" if has_time else ""


def _format_kind(format_id: int, custom: dict[int, str]) -> str:
    """The display kind of number format *format_id*; *custom* maps ids to known kinds."""
    if format_id in custom:
        return custom[format_id]
    if format_id in _BUILTIN_DATE_FORMATS:
        return "date"
    if format_id in _BUILTIN_DATETIME_FORMATS:
        return "datetime"
    if format_id in _BUILTIN_TIME_FORMATS:
        return "time"
    return "percent" if format_id in _BUILTIN_PERCENT_FORMATS else ""


def _int_or(raw: str | None, default: int) -> int:
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


def _cell_formats(package: _Package, rels: list[tuple[str, str, str]]) -> list[str]:
    """The display kind of every cell style index (``c/@s``), from ``styles.xml``."""
    part = next((p for _i, kind, p in rels if kind == "styles"), "xl/styles.xml")
    if not package.has(part):
        return []
    styles = package.xml(part)
    custom: dict[int, str] = {}
    formats = _first(styles, "numFmts")
    if formats is not None:
        for item in _children(formats, "numFmt"):
            code = (item.get("formatCode") or "")[:_MAX_FORMAT_CODE]
            custom[_int_or(item.get("numFmtId"), -1)] = _classify_format(code)
    cell_xfs = _first(styles, "cellXfs")
    if cell_xfs is None:
        return []
    return [_format_kind(_int_or(xf.get("numFmtId"), 0), custom)
            for xf in _children(cell_xfs, "xf")]


def _plain_number(value: float) -> str:
    if value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return format(value, ".15g")


def _serial_text(serial: float, kind: str, epoch_1904: bool) -> str | None:
    """An Excel date serial as ISO text, or ``None`` when it is not a plausible date."""
    first_day = 0 if epoch_1904 else 1  # serial 0 is 1904-01-01, but "1900-01-00"
    if kind != "time" and not first_day <= serial <= _MAX_EXCEL_SERIAL:
        return None
    if kind == "time":
        serial %= 1
    if epoch_1904:
        base = datetime(1904, 1, 1)
    else:  # Excel counts the nonexistent 1900-02-29 as day 60
        base = datetime(1899, 12, 31) if serial < 60 else datetime(1899, 12, 30)
    moment = base + timedelta(seconds=round(serial * 86400))
    day = f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
    clock = f"{moment.hour:02d}:{moment.minute:02d}"
    if moment.second:
        clock += f":{moment.second:02d}"
    if kind == "date":
        return day
    return clock if kind == "time" else f"{day} {clock}"


def _number_text(raw: str, kind: str, epoch_1904: bool) -> str:
    try:
        value = float(raw)
    except ValueError:
        return raw
    if not math.isfinite(value):
        return raw
    if kind in ("date", "datetime", "time"):
        converted = _serial_text(value, kind, epoch_1904)
        if converted is not None:
            return converted
    if kind == "percent":
        return _plain_number(value * 100) + "%"
    return _plain_number(value)


@dataclass(frozen=True)
class _SheetContext:
    shared: list[str]
    formats: list[str]
    epoch_1904: bool


def _cell_text(cell: _XmlNode, context: _SheetContext) -> str:
    cell_type = cell.get("t") or "n"
    if cell_type == "inlineStr":
        inline = _first(cell, "is")
        return _rich_text(inline) if inline is not None else ""
    value = _first(cell, "v")
    raw = (value.text or "") if value is not None else ""
    if not raw:
        return ""
    if cell_type == "s":
        index = _int_or(raw.strip(), -1)
        return context.shared[index] if 0 <= index < len(context.shared) else ""
    if cell_type == "b":
        return "TRUE" if raw.strip() == "1" else "FALSE"
    if cell_type == "str":
        return _xlsx_string(raw)
    if cell_type in ("e", "d"):
        return raw
    style = _int_or(cell.get("s"), 0)
    kind = context.formats[style] if 0 <= style < len(context.formats) else ""
    return _number_text(raw.strip(), kind, context.epoch_1904)


def _column_index(ref: str | None) -> int | None:
    match = _CELL_REF.match(ref or "")
    if match is None:
        return None
    index = 0
    for letter in match.group(1).upper():
        index = index * 26 + (ord(letter) - ord("A") + 1)
    return index - 1


_SHEET_CELL = frozenset({"c"})
_SHEET_ROW = frozenset({"row"})


def _under(ancestors: Sequence[_XmlNode], *names: str) -> bool:
    """True when the ancestors below the root are exactly *names* (local names)."""
    return (len(ancestors) == len(names) + 1
            and all(_local(node.tag) == name for node, name in zip(ancestors[1:], names,
                                                                    strict=True)))


def _sheet_rows(package: _Package, part: str, context: _SheetContext,
                guard: _Guard) -> list[list[str]]:
    """The worksheet's non-empty cells as rows of text, read one cell at a time.

    Cells come from ``worksheet/sheetData/row/c``; each ``row`` end closes a row. Empty
    cells cost nothing, filled ones spend from the document's text budget.
    """
    sparse: list[dict[int, str]] = []
    cells: dict[int, str] = {}
    position = 0
    row: _XmlNode | None = None  # the open row whose place in the sheet was checked
    for node, ancestors in package.blocks(part, _SHEET_CELL, _SHEET_ROW):
        if _local(node.tag) == "row":
            if _under(ancestors, "sheetData"):
                if cells:
                    sparse.append(cells)
                cells, position, row = {}, 0, None
            continue
        if not ancestors or ancestors[-1] is not row:
            if not _under(ancestors, "sheetData", "row"):
                continue
            row = ancestors[-1]
        column = _column_index(node.get("r"))
        column = position if column is None else column
        position = column + 1
        if column >= MAX_SHEET_COLUMNS:
            continue
        text = _cell_text(node, context)
        if text.strip():
            guard.spend(len(text) + 3)
            cells[column] = text
    used = sorted({column for row in sparse for column in row})
    return [[row.get(column, "") for column in used] for row in sparse]


def _workbook_sheets(workbook: _XmlNode,
                     rels: list[tuple[str, str, str]]) -> Iterator[tuple[str, str]]:
    """``(sheet name, worksheet part)`` in tab order; chart sheets have no rows and are skipped."""
    targets = {rel_id: part for rel_id, kind, part in rels if kind == "worksheet"}
    sheets = _first(workbook, "sheets")
    if sheets is None:
        return
    for number, sheet in enumerate(_children(sheets, "sheet"), start=1):
        part = targets.get(_attr(sheet, "id") or "")
        if part:
            yield (sheet.get("name") or f"Sheet{number}").strip(), part


def _uses_1904(workbook: _XmlNode) -> bool:
    """``workbookPr/@date1904`` is an xsd:boolean; the tree has one spelling parser."""
    props = _first(workbook, "workbookPr")
    return props is not None and truthy(props.get("date1904"))


def _xlsx(data: bytes, guard: _Guard) -> Extracted:
    segments: list[Segment] = []
    with _ooxml_package(data, guard) as package:
        workbook_part = package.main_part("xl/workbook.xml")
        workbook = package.xml(workbook_part)
        rels = package.relationships(workbook_part)
        context = _SheetContext(shared=_shared_strings(package, rels),
                                formats=_cell_formats(package, rels),
                                epoch_1904=_uses_1904(workbook))
        for name, part in _workbook_sheets(workbook, rels):
            guard.tick()
            if not package.has(part):
                continue
            table = markdown_table(_sheet_rows(package, part, context, guard))
            if table:
                segments.append(Segment(None, clean_text(f"## {name}\n\n{table}")))
    return Extracted(tuple(segments), page_count=None)


# ── PPTX ─────────────────────────────────────────────────────────────────────────────

def _pptx_txbody_lines(tx_body: _XmlNode) -> list[str]:
    lines: list[str] = []
    for child in tx_body:
        if _local(child.tag) != "p":
            continue
        level = 0
        bullet_prefix = ""
        for p_child in child:
            if _local(p_child.tag) == "pPr":
                raw_lvl = p_child.get("lvl") or "0"
                if raw_lvl.isdigit():
                    level = min(6, int(raw_lvl))
                for b_node in p_child:
                    b_tag = _local(b_node.tag)
                    if b_tag == "buNone":
                        bullet_prefix = ""
                        break
                    if b_tag in ("buChar", "buAutoNum"):
                        bullet_prefix = "- "
                if level > 0 and not bullet_prefix:
                    bullet_prefix = "- "
        para = _paragraph_text(child).strip()
        if para:
            indent = "  " * level if bullet_prefix else ""
            lines.append(f"{indent}{bullet_prefix}{para}")
    return lines


def _pptx_placeholder_kind(shape: _XmlNode) -> str:
    nv_sp = _first(shape, "nvSpPr")
    nv_pr = _first(nv_sp, "nvPr") if nv_sp is not None else None
    ph = _first(nv_pr, "ph") if nv_pr is not None else None
    if ph is None:
        return ""
    return (ph.get("type") or "body").strip()


def _pptx_walk_sp_tree(container: _XmlNode) -> tuple[str, list[str]]:
    title = ""
    blocks: list[str] = []
    for child in container:
        name = _local(child.tag)
        if name == "sp":
            ph_kind = _pptx_placeholder_kind(child)
            if ph_kind in ("sldNum", "dt", "ftr"):
                continue
            tx_body = _first(child, "txBody")
            if tx_body is None:
                continue
            tx_lines = _pptx_txbody_lines(tx_body)
            if not tx_lines:
                continue
            if ph_kind in ("title", "ctrTitle") and not title:
                title = " ".join(item.lstrip("- ").strip() for item in tx_lines).strip()
            else:
                blocks.extend(tx_lines)
        elif name == "graphicFrame":
            graphic = _first(child, "graphic")
            gdata = _first(graphic, "graphicData") if graphic is not None else None
            tbl = _first(gdata, "tbl") if gdata is not None else None
            if tbl is not None:
                table_md = _docx_table(tbl)
                if table_md:
                    blocks.append(table_md)
        elif name == "grpSp":
            sub_title, sub_blocks = _pptx_walk_sp_tree(child)
            if sub_title and not title:
                title = sub_title
            blocks.extend(sub_blocks)
    return title, blocks


def _pptx_slide_parts(package: _Package, pres_part: str) -> list[str]:
    rels = {rel_id: part for rel_id, kind, part in package.relationships(pres_part) if kind == "slide"}
    pres = package.xml(pres_part)
    sld_id_lst = _first(pres, "sldIdLst")
    ordered: list[str] = []
    if sld_id_lst is not None:
        for sld_id in _children(sld_id_lst, "sldId"):
            part = rels.get(_attr(sld_id, "id") or "")
            if part and package.has(part):
                ordered.append(part)
    if ordered:
        return ordered
    return sorted(
        (part for part in rels.values() if package.has(part)),
        key=lambda p: (int(m.group(1)) if (m := re.search(r"slide(\d+)\.xml$", p)) else 10**9, p),
    )


def _pptx(data: bytes, guard: _Guard) -> Extracted:
    segments: list[Segment] = []
    with _ooxml_package(data, guard) as package:
        pres_part = package.main_part("ppt/presentation.xml")
        if not package.has(pres_part):
            raise ExtractionError("invalid_file", "the presentation has no presentation.xml")
        slide_parts = _pptx_slide_parts(package, pres_part)
        count = len(slide_parts)
        if count > MAX_PDF_PAGES:
            raise ExtractionError("too_many_pages", f"{count} slides", page_count=count)
        for index, part in enumerate(slide_parts, start=1):
            guard.tick()
            slide_root = package.xml(part)
            csld = _first(slide_root, "cSld")
            sp_tree = _first(csld, "spTree") if csld is not None else None
            title, blocks = _pptx_walk_sp_tree(sp_tree) if sp_tree is not None else ("", [])
            notes_blocks: list[str] = []
            for _rid, rel_kind, target in package.relationships(part):
                if rel_kind == "notesSlide" and package.has(target):
                    notes_root = package.xml(target)
                    ncsld = _first(notes_root, "cSld")
                    nsp = _first(ncsld, "spTree") if ncsld is not None else None
                    if nsp is not None:
                        ntitle, nlines = _pptx_walk_sp_tree(nsp)
                        if ntitle:
                            notes_blocks.append(ntitle)
                        notes_blocks.extend(nlines)
                    break
            if not (title or blocks or notes_blocks):
                continue
            header = f"## Slide {index}: {title}" if title else f"## Slide {index}"
            parts_txt = [header, *blocks]
            if notes_blocks:
                parts_txt.append("### Speaker Notes")
                parts_txt.extend(notes_blocks)
            text = clean_text("\n\n".join(parts_txt))
            if text:
                guard.spend(len(text))
                segments.append(Segment(index, text))
    return Extracted(tuple(segments), page_count=count)


# ── CSV and plain text ───────────────────────────────────────────────────────────────

def sniff_delimiter(text: str) -> str:
    """The CSV delimiter among ``, ; TAB |`` (``csv.Sniffer`` first, then a count)."""
    lines = text[:_CSV_SNIFF_CHARS].split("\n")
    if len(text) > _CSV_SNIFF_CHARS and len(lines) > 1:
        lines.pop()  # cut short by the sample window
    sample = "\n".join(lines[:_CSV_SNIFF_LINES])
    try:
        return csv.Sniffer().sniff(sample, delimiters=_CSV_DELIMITERS).delimiter
    except csv.Error:
        first_line = sample.split("\n", 1)[0]
        counts = {delimiter: first_line.count(delimiter) for delimiter in _CSV_DELIMITERS}
        best = max(counts, key=lambda delimiter: counts[delimiter])
        return best if counts[best] else ","


def _csv(data: bytes, guard: _Guard) -> Extracted:
    text = decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.reader(io.StringIO(text), delimiter=sniff_delimiter(text), quotechar='"')
    rows: list[list[str]] = []
    try:
        for number, row in enumerate(reader):
            if number % _TICK_EVERY_ROWS == 0:
                guard.tick()
            guard.spend(sum(len(cell) + 3 for cell in row))
            rows.append(row)
    except csv.Error as exc:
        raise ExtractionError("invalid_file", f"malformed CSV ({exc})") from exc
    return Extracted(_single(clean_text(markdown_table(rows))), page_count=None)


def _plain(data: bytes, guard: _Guard) -> Extracted:
    guard.tick()
    text = clean_text(decode_text(data))
    guard.spend(len(text))
    return Extracted(_single(text), page_count=None)


_HANDLERS: dict[str, Callable[[bytes, _Guard], Extracted]] = {
    "pdf": _pdf, "docx": _docx, "xlsx": _xlsx, "pptx": _pptx, "csv": _csv, "txt": _plain, "md": _plain,
}


# ── entry points ─────────────────────────────────────────────────────────────────────

def _extract_bytes_impl(data: bytes, kind: str, *, timeout: float | None,
                        allow_ocr: bool,
                        progress: Callable[[str, int, float, int], None] | None = None) -> Extracted:
    """Extract the text of *data* as a *kind* file (synchronous; see :func:`extract_document`).

    Raises :class:`ExtractionError` — ``no_text`` when nothing readable came out (a
    scanned PDF without a text layer, an empty sheet).
    """
    handler = _HANDLERS.get(kind)
    if handler is None:
        raise ExtractionError("invalid_file", f"unsupported kind {kind!r}")
    guard = _Guard(timeout, MAX_TEXT_CHARS)
    try:
        extracted = (_pdf(data, guard, allow_ocr=allow_ocr, progress=progress)
                     if kind == "pdf" else handler(data, guard))
    except ExtractionError:
        raise
    except (ParseError, DefusedXmlException, csv.Error, ValueError, KeyError, IndexError,
            RecursionError) as exc:
        raise ExtractionError("invalid_file",
                              f"{kind} could not be parsed ({type(exc).__name__})") from exc
    if not any(_HAS_WORD.search(segment.text) for segment in extracted.segments):
        raise ExtractionError("no_text", "no readable text", page_count=extracted.page_count)
    return extracted


def extract_bytes(data: bytes, kind: str, *, timeout: float | None = None) -> Extracted:
    """Synchronous extraction. Native OCR is never invoked through this entry point."""
    return _extract_bytes_impl(data, kind, timeout=timeout, allow_ocr=False)


def _extract_bytes_in_child(data: bytes, kind: str, *, timeout: float,
                            progress: Callable[[str, int, float, int], None] | None = None) -> Extracted:
    """Extraction-child-only entry point for opt-in native OCR."""
    return _extract_bytes_impl(data, kind, timeout=timeout, allow_ocr=True, progress=progress)


_CONTAINED_KINDS = frozenset({"pdf", "docx", "xlsx", "pptx"})


async def extract_document(data: bytes, kind: str, *,
                           timeout: float = EXTRACT_TIMEOUT_SECONDS,
                           ocr: bool = True) -> Extracted:
    """:func:`extract_bytes` off-loop, bounded at *timeout* → ``timeout``.

    The bound counts from submission, so under a burst a queued file times out rather
    than waiting without limit. Opt-in PDF/OOXML children are killed and reaped before
    returning; legacy pool workers stop only at their cooperative checkpoints.
    *ocr* False reads only the file's own text, even where OCR is turned on.
    """
    if kind in _CONTAINED_KINDS and env_flag("NERVA_WORKSPACE_KILLABLE_EXTRACTION", False):
        from agents.core.workspace.extract_process import extract_in_child

        return await extract_in_child(data, kind, timeout=timeout, ocr=ocr)
    job = asyncio.get_running_loop().run_in_executor(
        _POOL, functools.partial(extract_bytes, data, kind, timeout=timeout))
    try:
        return await asyncio.wait_for(job, timeout)
    except TimeoutError as exc:
        raise ExtractionError("timeout", f"no result within {timeout:g} s") from exc
