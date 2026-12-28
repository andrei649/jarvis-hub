"""How every door into Nerva reads a document: which files it takes, what it says of the rest (H444, H536, H576).

``file_read``, the files and passages of the chat page, ``@file:`` in a message and a file sent on
Telegram answer from here, so the same file gives the same text, the same named gaps and the same
refusal, whoever asks:

* :func:`detect` names the reader for a file, from its bytes first. A document that Nerva does not
  read (an old ``.doc``, a locked workbook, a Keynote deck) is :class:`Unsupported`, with what to do.
* :func:`notes` puts what a text does not hold into sentences, with the pages it is about.
* :func:`page_range` reads ``"3-7"``; :class:`Units` finds those pages, slides, sheets or cells in a text.

Parsing itself is in :mod:`agents.core.local_docs` and :mod:`agents.core.document_formats`.
"""

from __future__ import annotations

import codecs
import io
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .local_docs import DOC_EXTS, page_ranges

#: What Nerva reads, in the words every refusal and the tool's own description use.
READS = ("PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), OpenDocument (.odt, .ods), EPUB, RTF, "
         "Jupyter notebook (.ipynb) and text files")
#: The documents that have numbered parts, and what one part is called.
UNITS = {".pdf": "page", ".pptx": "slide", ".xlsx": "sheet", ".ods": "sheet", ".ipynb": "cell", ".epub": "chapter"}
ENDINGS = frozenset(DOC_EXTS)
ZIPPED = frozenset({".docx", ".xlsx", ".pptx", ".ods", ".odt", ".epub"})
#: How much of a file :func:`detect` needs.
HEAD_BYTES = 8192

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = b"PK\x03\x04"
_LOCKED = "EncryptedPackage".encode("utf-16-le")
_WORD, _EXCEL, _SLIDES = ".docx", ".xlsx", ".pptx"
#: The documents that are not read: what each is, and the format to save it in.
_OTHERS = {
    ".doc": ("a Word file of the old format", _WORD), ".dot": ("a Word template of the old format", _WORD),
    ".xls": ("an Excel file of the old format", _EXCEL), ".xlt": ("an Excel template of the old format", _EXCEL),
    ".ppt": ("a PowerPoint file of the old format", _SLIDES), ".pps": ("a PowerPoint show of the old format", _SLIDES),
    ".docm": ("a Word file with macros", _WORD), ".dotx": ("a Word template", _WORD), ".dotm": ("a Word template", _WORD),
    ".xlsm": ("an Excel file with macros", _EXCEL), ".xlsb": ("a binary Excel file", _EXCEL),
    ".xltx": ("an Excel template", _EXCEL), ".xltm": ("an Excel template", _EXCEL),
    ".pptm": ("a PowerPoint file with macros", _SLIDES), ".ppsx": ("a PowerPoint show", _SLIDES),
    ".potx": ("a PowerPoint template", _SLIDES), ".potm": ("a PowerPoint template", _SLIDES),
    ".odp": ("an OpenDocument presentation", _SLIDES), ".odg": ("an OpenDocument drawing", ".pdf"),
    ".ott": ("an OpenDocument template", ".odt"), ".ots": ("an OpenDocument template", ".ods"),
    ".pages": ("an Apple Pages file", _WORD), ".numbers": ("an Apple Numbers file", _EXCEL),
    ".key": ("an Apple Keynote file", _SLIDES), ".wpd": ("a WordPerfect file", _WORD), ".wps": ("a Works file", _WORD),
    ".hwp": ("a Hangul file", _WORD), ".pub": ("a Publisher file", ".pdf"), ".vsd": ("a Visio drawing", ".pdf"),
    ".vsdx": ("a Visio drawing", ".pdf"), ".one": ("a OneNote file", ".pdf"), ".xps": ("an XPS file", ".pdf"),
    ".oxps": ("an XPS file", ".pdf"), ".djvu": ("a DjVu file", ".pdf"), ".mobi": ("a Kindle book", ".epub"),
    ".azw": ("a Kindle book", ".epub"), ".azw3": ("a Kindle book", ".epub"), ".msg": ("an Outlook message", ".pdf"),
}
OTHER_ENDINGS = frozenset(_OTHERS)


class Unsupported(ValueError):
    """A document that Nerva does not read. ``format`` is its ending, the text says why and what to do."""

    def __init__(self, ending: str, text: str) -> None:
        super().__init__(text)
        self.format = ending.lstrip(".") or "unknown"


def _save_as(ending: str) -> str:
    return f"open it in the program that made it and save it as {ending}"


_ZIP_PARTS = ((_WORD, b"word/"), (_EXCEL, b"xl/"), (_SLIDES, b"ppt/"), (".epub", b"application/epub+zip"),
              (".odt", b"application/vnd.oasis.opendocument.textPK"),
              (".ods", b"application/vnd.oasis.opendocument.spreadsheetPK"))


def _zip_kind(data: bytes) -> str:
    """The document format whose parts a ZIP names in its first bytes, or "" for another archive."""
    return next((ending for ending, part in _ZIP_PARTS if part in data[:HEAD_BYTES]), "")


def not_read(name: str) -> str:
    """Why a file is not read, when its ending alone says so, or "". An old Office ending does not: a web page
    or a rich text often has one."""
    ending = Path(name).suffix.lower()
    if ending not in _OTHERS or ending in (".doc", ".xls", ".ppt"):
        return ""
    what, better = _OTHERS[ending]
    return f"this is {what}, which Nerva does not read: {_save_as(better)}"


def detect(name: str, data: bytes) -> str:
    """The reader for a file called *name* that begins with *data*: a document ending such as
    ``.pdf``, or "" for a file that is no document Nerva knows (text, most often). Bytes decide
    before the name: an ``.xls`` that a web page saved as text is text, and an RTF or a newer Word
    file called ``.doc`` is read as what it is. Raises :class:`Unsupported` for a document that is not read."""
    ending = Path(name).suffix.lower()
    if data.startswith(b"%PDF-") or ending == ".pdf" and b"%PDF-" in data[:1024]:
        return ".pdf"
    if data.startswith(b"{\\rtf"):
        return ".rtf"
    if data.startswith(_OLE):
        if ending in ZIPPED or _LOCKED in data:
            better = ending if ending in ZIPPED else _OTHERS.get(ending, ("", _WORD))[1]
            raise Unsupported(ending, "this file is protected with a password, or is an Office file of the old format "
                                      f"under a new name: {_save_as(better)} without a password")
        what, better = _OTHERS.get(ending, ("an Office file of the old format, or a file of another program", ".docx, .xlsx or .pptx"))
        raise Unsupported(ending, f"this is {what}, which Nerva does not read: {_save_as(better)}")
    if data.startswith(_ZIP):
        if ending in ZIPPED:
            return ending
        inside = _zip_kind(data)
        if inside and (not ending or ending in (".doc", ".xls", ".ppt") and inside == _OTHERS[ending][1]):
            return inside           # the newer format under an old name, or a file without an ending
        if ending in _OTHERS:
            what, better = _OTHERS[ending]
            raise Unsupported(ending, f"this is {what}, which Nerva does not read: {_save_as(better)}")
        raise Unsupported(ending, f"this is an archive, which is not read as a whole: take out the file you mean. Nerva reads {READS}")
    if ending in _OTHERS and ending not in (".pages", ".numbers", ".key") and b"\x00" in data[:HEAD_BYTES]:
        what, better = _OTHERS[ending]
        raise Unsupported(ending, f"this is {what}, which Nerva does not read: {_save_as(better)}")
    return ending if ending == ".ipynb" else ""


def not_utf8(path: Path) -> bool:
    """Whether the first 8 MB of a file hold bytes that are no UTF-8 text."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with path.open("rb") as handle:
            for _ in range(128):
                chunk = handle.read(65_536)
                decoder.decode(chunk, final=not chunk)
                if not chunk:
                    break
    except UnicodeDecodeError:
        return True
    return False


def why_unreadable(suffix: str, data: bytes) -> str:
    """Why a parser gave nothing for a *suffix* file, as far as the file itself proves it, or ""."""
    try:
        if suffix == ".pdf":
            import pypdf

            reader = pypdf.PdfReader(io.BytesIO(data))
            locked = reader.is_encrypted and not reader.decrypt("")
        elif suffix in ZIPPED:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
                locked = "META-INF/rights.xml" in names or (
                    "META-INF/manifest.xml" in names and archive.getinfo("META-INF/manifest.xml").file_size < 1_000_000
                    and b"encryption-data" in archive.read("META-INF/manifest.xml"))
        else:
            return ""
    except Exception:  # noqa: BLE001 - a file too damaged to say why
        return ""
    return "the file is protected with a password: save a copy without it" if locked else ""


# ── what a text does not hold ────────────────────────────────────────────────

_LEFT_OUT = {
    "equations": ("equation", "equations"), "comments": ("comment", "comments"),
    "formulas_without_result": ("result of a formula", "results of formulas"),
    "headers_footers": ("header or footer", "headers and footers"), "repeated_cells": ("repeated cell", "repeated cells"),
    "text_boxes": ("text box", "text boxes"),
    "outputs": ("output of a kind that is no text", "outputs of a kind that is no text")}
_VISUALS = {"images": ("picture", "pictures"), "charts": ("chart", "charts"), "diagrams": ("diagram", "diagrams"),
            "embedded_objects": ("embedded object", "embedded objects")}


def _counted(counts: Mapping[str, Any], names: Mapping[str, tuple[str, str]]) -> str:
    return _list([f"{counts[kind]} {one if counts[kind] == 1 else more}"
                  for kind, (one, more) in names.items() if counts.get(kind)])


def _list(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]]) if len(words) > 1 else "".join(words)


def left_out_words(counts: Mapping[str, int]) -> str:
    return _counted(counts, _LEFT_OUT)


def visual_words(counts: Mapping[str, Any]) -> str:
    return _counted(counts, _VISUALS)


def _spans(ranges: Sequence[Mapping[str, Any]], omitted: int, unit: str) -> tuple[str, bool]:
    """``"pages 2-3 and 7"`` for a listed set of ranges, and whether it is more than one page."""
    pairs = [(row[f"start_{unit}"], row[f"end_{unit}"]) for row in ranges]
    many = omitted > 0 or len(pairs) > 1 or pairs[0][0] != pairs[0][1]
    words = [str(start) if start == end else f"{start}-{end}" for start, end in pairs]
    more = [f"{omitted} more ranges" if omitted > 1 else "1 more range"] if omitted > 0 else []
    return f"{unit}{'s' if many else ''} {_list(words + more)}", many


def notes(annotations: Mapping[str, Any]) -> list[str]:
    """What the text of a document does not hold, as sentences for a person and for a model. *annotations* is
    what :func:`agents.core.file_tools._parse_document` says beside the text."""
    out: list[str] = []
    stopped = annotations.get("extraction_incomplete")
    if stopped:
        out.append(f"only the first {stopped['units_read']} of its {stopped['units_total']} {stopped['unit']}s were read")
    warning = annotations.get("coverage_warning") or {}
    if warning.get("gaps"):
        where, many = _spans(warning["gaps"], warning["omitted_gap_count"], "page")
        out.append(f"{where} of its {warning['total_pages']} {'hold' if many else 'holds'} no text that can be read, such as a scan")
    if warning.get("garbled_ranges"):
        where, _many = _spans(warning["garbled_ranges"], warning["omitted_garbled_range_count"], "page")
        out.append(f"the text of {where} cannot be read: the letters are garbled")
    if missing := left_out_words(warning):
        out.append(f"not in the text: {missing}")
    visual = annotations.get("visual_content") or {}
    unit = visual.get("unit", "page")
    if visual.get("mostly_image_ranges"):
        where, many = _spans(visual["mostly_image_ranges"], visual["omitted_mostly_image_range_count"], unit)
        out.append(f"{where} {'are' if many else 'is'} mostly a picture, and what it shows is not in the text")
    if words := visual_words(visual):
        out.append(f"what its {words} show{'s' if words.startswith('1 ') and ' and ' not in words else ''} is not in the text")
    elif visual.get("ranges"):
        where, _many = _spans(visual["ranges"], visual["omitted_range_count"], unit)
        out.append(f"what the pictures on {where} show is not in the text")
    return out


# ── parts of a document ──────────────────────────────────────────────────────

_RANGE = re.compile(r"\s*(\d{1,7})\s*(?:(-)\s*(\d{1,7})?\s*)?", re.ASCII)


def page_range(value: object) -> tuple[int, int | None] | None:
    """``"3"``, ``"3-7"`` or ``"3-"`` (to the end) as first and last, or ``None`` when it is none of them."""
    if type(value) is int:
        value = str(value)
    match = _RANGE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    first, last = int(match[1]), int(match[3]) if match[3] else None if match[2] else int(match[1])
    return (first, last) if first >= 1 and (last is None or last >= first) else None


@dataclass(frozen=True)
class Units:
    """Where the numbered parts of a document stand in its text: ``spans`` holds (number, start, end) in
    bytes of UTF-8, in order, for each part that gave text; ``read`` of ``total`` parts were read."""

    unit: str
    total: int
    read: int
    spans: tuple[tuple[int, int, int], ...]

    @classmethod
    def of(cls, unit: str, texts: Sequence[str], *, total: int, read: int, numbers: Sequence[int] = (),
           separator: str = "\n") -> Units:
        spans, at = [], 0
        for number, text in zip(numbers or range(1, len(texts) + 1), texts, strict=True):
            size = len(text.encode("utf-8"))
            spans.append((number, at, at + size))
            at += size + len(separator)
        return cls(unit, total, read, tuple(spans))

    def clip(self, first: int, last: int | None) -> tuple[int, int]:
        """The parts from *first* to *last* that were read, or ``ValueError`` with why there are none."""
        if first > self.total:
            raise ValueError(f"this document has {self.total} {self.unit}{'' if self.total == 1 else 's'}")
        if first > self.read:
            raise ValueError(f"only the first {self.read} of its {self.total} {self.unit}s could be read, because of "
                             "the limits on time and size")
        return first, self.read if last is None else min(last, self.read)

    def without_text(self, first: int, last: int) -> str:
        """Which of the parts from *first* to *last* gave no text: ``"2-3, 7"``, or ""."""
        worded = {number for number, start, end in self.spans if end > start}
        missing = [number for number in range(first, last + 1) if number not in worded]
        found = page_ranges(missing, unit="part")
        shown = [str(row["start_part"]) if row["start_part"] == row["end_part"] else f"{row['start_part']}-{row['end_part']}"
                 for row in found["ranges"]]
        return ", ".join([*shown, *([f"and {found['omitted_range_count']} more"] if found["ranges_truncated"] else [])])

    def bytes_of(self, first: int, last: int) -> tuple[int, int]:
        """The bytes of the text that parts *first* to *last* take (an empty stretch when they gave none)."""
        found = [(start, end) for number, start, end in self.spans if first <= number <= last]
        return (found[0][0], found[-1][1]) if found else (0, 0)

    def ends(self, carried: int) -> str:
        """Where the first *carried* bytes of the text end: ``"page 31 of 120"``."""
        seen = self.at(0, carried)
        return f"{self.unit} {seen[1] if seen else 0} of {self.total}"

    def at(self, start: int, end: int) -> tuple[int, int] | None:
        """The first and the last part that bytes *start* to *end* of the text touch."""
        touched = [number for number, begin, stop in self.spans if begin < end and stop > start]
        return (touched[0], touched[-1]) if touched else None


__all__ = ["ENDINGS", "HEAD_BYTES", "OTHER_ENDINGS", "READS", "UNITS", "ZIPPED", "Units", "Unsupported", "detect", "left_out_words",
           "not_read", "not_utf8", "notes", "page_range", "visual_words", "why_unreadable"]
