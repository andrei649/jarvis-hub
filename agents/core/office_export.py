"""Local, data-only Word and spreadsheet exports."""

import contextlib
import math
import re
import tempfile
import unicodedata
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, extract_zip_bytes
from agents.core.workbook_formulas import (
    Cell,
    FormulaError,
    Node,
    NotCalculated,
    OpaqueText,
    Value,
    bind_sheets,
    calculate,
    dependents,
    formula_text,
    named_areas,
    parse_formula,
    sheet_index,
    shifted,
)

WORD_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
_LIST = re.compile(r"^(\s*)(?:([-*+])|(\d+)\.)\s+(.+)$")
_TASK_BOX = re.compile(r"^\[([ xX])\]\s+(.+)$")
_BLOCKQUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_HRULE = re.compile(r"^\s{0,3}(?:-\s*-\s*-[-\s]*|\*\s*\*\s*\*[\*\s]*)\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,14})\.[0-9]{1,30}")
_OOXML_ESCAPE = re.compile(r"_(?=[xX][0-9A-Fa-f]{4}_)")
_BAD_SHEET_CHARS = re.compile(r"[:\\/?*\[\]\x00-\x1f]")
_OFFICE_ZIP_DATE = (2026, 1, 1, 0, 0, 0)


def _zip_package(parts: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            info = ZipInfo(name, date_time=_OFFICE_ZIP_DATE)
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, content)
    return output.getvalue()


def _valid_xml(text: str) -> bool:
    return all(char in "\t\n\r" or 0x20 <= ord(char) <= 0xD7FF
               or 0xE000 <= ord(char) <= 0xFFFD
               or 0x10000 <= ord(char) <= 0x10FFFF for char in text)


def _cells(line: str) -> list[str]:
    return [part.strip() for part in line.strip().strip("|").split("|")]


def _add_inline_strong(paragraph, text: str) -> None:
    # shortcut: only inline **strong** is styled; extend here if more Markdown styles are needed.
    if "**" not in text:
        paragraph.add_run(text)
        return
    code_ends = {}
    next_tick = {}
    for match in reversed(list(re.finditer(r"`+", text))):
        width = match.end() - match.start()
        if width in next_tick:
            code_ends[match.start()] = next_tick[width]
        next_tick[width] = match.end()
    plain: list[str] = []
    pending: list[str] | None = None
    runs: list[tuple[str, bool]] = []
    index = 0
    while index < len(text):
        if text.startswith("\\**", index):
            (pending if pending is not None else plain).append("**")
            index += 3
        elif text.startswith("\\`", index) and index + 1 in code_ends:
            (pending if pending is not None else plain).append("`")
            index += 2
        elif index in code_ends:
            end = code_ends[index]
            (pending if pending is not None else plain).append(text[index:end])
            index = end
        elif text.startswith("**", index):
            if pending is None:
                pending = []
            else:
                strong = "".join(pending)
                if strong and not strong[0].isspace() and not strong[-1].isspace():
                    if plain:
                        runs.append(("".join(plain), False))
                        plain = []
                    runs.append((strong, True))
                    pending = None
                else:
                    plain.extend(["**", *pending])
                    pending = []
            index += 2
        else:
            (pending if pending is not None else plain).append(text[index])
            index += 1
    if pending is not None:
        plain.extend(["**", *pending])
    if plain:
        runs.append(("".join(plain), False))
    for value, strong in runs:
        paragraph.add_run(value).bold = True if strong else None


def create_docx(text: str) -> bytes:
    """Build a readable Word document from bounded plain or simple Markdown text."""
    if not isinstance(text, str) or not text or len(text) > 65536 or not _valid_xml(text):
        raise ValueError("invalid document text")

    from docx import Document
    from docx.shared import Pt

    document = Document()
    lines = text.splitlines()
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            _add_inline_strong(document.add_paragraph(), "\n".join(paragraph))
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        heading = _HEADING.match(line)
        item = _LIST.match(line)
        quote = _BLOCKQUOTE.match(line)
        hrule = _HRULE.match(line)
        fence = re.match(r"^\s*(`{3,})", line)
        if not line.strip():
            flush()
        elif fence:
            flush()
            code = []
            index += 1
            while index < len(lines) and not (set(lines[index].strip()) == {"`"}
                                               and len(lines[index].strip()) >= len(fence.group(1))):
                code.append(lines[index])
                index += 1
            run = document.add_paragraph().add_run("\n".join(code))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
        elif heading:
            flush()
            _add_inline_strong(document.add_heading(level=len(heading.group(1))), heading.group(2))
        elif hrule:
            flush()
            hr_para = document.add_paragraph()
            hr_run = hr_para.add_run("─" * 32)
            hr_run.font.size = Pt(8)
        elif quote:
            flush()
            q_lines = [quote.group(1)]
            while index + 1 < len(lines) and (nxt_q := _BLOCKQUOTE.match(lines[index + 1])):
                index += 1
                q_lines.append(nxt_q.group(1))
            q_para = document.add_paragraph()
            q_para.paragraph_format.left_indent = Pt(18)
            _add_inline_strong(q_para, "\n".join(q_lines))
            for run in q_para.runs:
                run.italic = True
        elif index + 1 < len(lines) and "|" in line and _TABLE_RULE.match(lines[index + 1]):
            flush()
            headers = _cells(line)
            index += 2
            body = []
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                body.append(_cells(lines[index]))
                index += 1
            values_by_row = [headers, *body]
            width = max(map(len, values_by_row))
            if width > 64 or width * len(values_by_row) > 4096:
                for values in values_by_row:
                    _add_inline_strong(document.add_paragraph(), " | ".join(values))
            else:
                table = document.add_table(rows=len(values_by_row), cols=width)
                table.style = "Table Grid"
                for row_num, (table_row, values) in enumerate(zip(table.rows, values_by_row, strict=True)):
                    for cell, value in zip(table_row.cells, values, strict=False):
                        _add_inline_strong(cell.paragraphs[0], value)
                        if row_num == 0:
                            for run in cell.paragraphs[0].runs:
                                run.bold = True
            continue
        elif item:
            flush()
            indent_spaces = len(item.group(1).expandtabs(2))
            bullet_mark, num_mark, item_body = item.group(2), item.group(3), item.group(4)
            if bullet_mark:
                task_m = _TASK_BOX.match(item_body)
                if task_m:
                    box_char = "☑" if task_m.group(1).lower() == "x" else "☐"
                    item_body = f"{box_char} {task_m.group(2)}"
                style_name = "List Bullet"
                if indent_spaces >= 4:
                    style_name = "List Bullet 3"
                elif indent_spaces >= 2:
                    style_name = "List Bullet 2"
                try:
                    p_item = document.add_paragraph(style=style_name)
                except KeyError:
                    p_item = document.add_paragraph(style="List Bullet")
                _add_inline_strong(p_item, item_body)
            else:
                _add_inline_strong(document.add_paragraph(), f"{num_mark}. {item_body}")
        else:
            paragraph.append(line)
        index += 1
    flush()
    output = BytesIO()
    document.save(output)
    with ZipFile(BytesIO(output.getvalue())) as source:
        parts = {
            info.filename: source.read(info.filename)
            for info in source.infolist()
            if not info.is_dir()
        }
    return _zip_package(parts)


def _column_name(number: int) -> str:
    name = ""
    while number:
        number, letter = divmod(number - 1, 26)
        name = chr(65 + letter) + name
    return name


def _number(text: str) -> bool:
    # Excel retains at most 15 significant decimal digits; keep everything else as text.
    return (len(text) <= 18 and bool(_NUMBER.fullmatch(text))
            and len(text.lstrip("-").replace(".", "").lstrip("0")) <= 15
            and text != "-0")


def _decimal(text: str) -> str | None:
    """*text* as a stored number when a formula may read the cell: also 12.50, which SUM would skip as text."""
    if _number(text):
        return text
    return _cached_value(float(text) + 0.0)[1] if _DECIMAL.fullmatch(text) else None


def _safe_formula(text: str, sheets: dict[str, str]) -> Node | None:
    """The allowlisted formula in *text*, naming only sheets of its own workbook, or None."""
    try:
        return bind_sheets(parse_formula(text), sheets)
    except FormulaError:
        return None


def _cached_value(value: Value) -> tuple[str, str] | None:
    """``(cell type, <v> text)`` for a formula's result; None leaves it to the spreadsheet app."""
    if value is None or isinstance(value, NotCalculated):
        return None
    if isinstance(value, FormulaError):
        return "e", value.code
    if isinstance(value, str):
        return "str", _OOXML_ESCAPE.sub("_x005F_", value)
    return "n", str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def _sanitize_sheet_title(raw: str, used_lower: set[str], fallback_idx: int) -> str:
    cleaned = _BAD_SHEET_CHARS.sub("_", (raw or "").strip()).strip("'")
    if not cleaned:
        cleaned = f"Sheet{fallback_idx}"
    base = cleaned[:31]
    candidate = base
    suffix_num = 2
    while candidate.lower() in used_lower:
        suffix = f" ({suffix_num})"
        candidate = f"{base[: 31 - len(suffix)]}{suffix}"
        suffix_num += 1
    used_lower.add(candidate.lower())
    return candidate


def _validate_rows(rows: list[list[str]]) -> int:
    if (not isinstance(rows, list) or not rows or len(rows) > 1001
            or any(not isinstance(row, list) or not row or len(row) > 64 for row in rows)):
        raise ValueError("invalid worksheet shape")
    total = 0
    for row in rows:
        for value in row:
            if (not isinstance(value, str) or len(value) > 32767 or not _valid_xml(value)
                    or len(value.encode("utf-16-le")) > 32767 * 2):
                raise ValueError("invalid cell text")
            total += len(value)
            if total > 100000:
                raise ValueError("worksheet text limit exceeded")
    return total


def _build_sheet_xml(
    rows: list[list[str]],
    *,
    namespace: str,
    freeze_header: bool,
    bold_header: bool,
    formulas: dict[tuple[int, int], tuple[str, Value]] | None,
) -> str:
    cells = []
    widths = [10] * max(map(len, rows))
    for row_num, row in enumerate(rows, 1):
        columns = []
        style_attr = ' s="1"' if (bold_header and row_num == 1) else ""
        for col_num, value in enumerate(row):
            widths[col_num] = max(widths[col_num], min(40, len(value) + 2))
            ref = f"{_column_name(col_num + 1)}{row_num}"
            formula = formulas.get((col_num + 1, row_num)) if formulas is not None else None
            if formula is not None:
                kind, cached = _cached_value(formula[1]) or ("n", "")
                type_attr = f' t="{kind}"' if kind != "n" else ""
                result = f"<v>{escape(cached, quote=False)}</v>" if cached else ""
                columns.append(f'<c r="{ref}"{style_attr}{type_attr}><f>{escape(formula[0], quote=False)}</f>{result}</c>')
            elif formulas is not None and not value:
                # An empty string would make arithmetic on the cell fail; a blank counts as 0.
                columns.append(f'<c r="{ref}"{style_attr}/>')
            elif number := (_decimal(value) if formulas is not None else value if _number(value) else None):
                columns.append(f'<c r="{ref}"{style_attr}><v>{number}</v></c>')
            else:
                safe = escape(_OOXML_ESCAPE.sub("_x005F_", value), quote=False).replace("\r", "&#13;")
                columns.append(
                    f'<c r="{ref}"{style_attr} t="inlineStr"><is><t xml:space="preserve">{safe}</t></is></c>'
                )
        cells.append(f'<row r="{row_num}">{"".join(columns)}</row>')
    column_xml = "".join(
        f'<col min="{number}" max="{number}" width="{width}" customWidth="1"/>'
        for number, width in enumerate(widths, 1)
    )
    views_xml = (
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        if freeze_header and len(rows) >= 2
        else ""
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{namespace}">'
        f"{views_xml}<cols>{column_xml}</cols><sheetData>{''.join(cells)}</sheetData></worksheet>"
    )


def _styles_xml(namespace: str) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="{namespace}">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs></styleSheet>'
    )


def _workbook_formulas(
    sheets: list[tuple[str, list[list[str]]]], *, link_sheets: bool,
) -> tuple[dict[str, dict[tuple[int, int], tuple[str, Value]]], list[str]]:
    """Each sheet's formula cells as ``(text, result)``, and the ``=`` cells that stay text."""
    index = sheet_index(title for title, _rows in sheets) if link_sheets else {}
    cells: dict[Cell, Value] = {}
    nodes: dict[Cell, Node] = {}
    kept: list[str] = []
    for title, rows in sheets:
        for row_num, row in enumerate(rows, 1):
            for col_num, value in enumerate(row, 1):
                key = (title, col_num, row_num)
                node = _safe_formula(value, index) if value.startswith("=") else None
                if node is not None:
                    nodes[key] = node
                    continue
                if value.startswith("="):
                    kept.append(f"{title}!{_column_name(col_num)}{row_num}")
                number = _decimal(value)
                cells[key] = float(number) if number else value or None
    formulas: dict[str, dict[tuple[int, int], tuple[str, Value]]] = {title: {} for title, _rows in sheets}
    for key, result in calculate(cells, nodes).items():
        formulas[key[0]][key[1:]] = (formula_text(nodes[key]), result)
    return formulas, kept


def create_xlsx_workbook(
    sheets: list[tuple[str, list[list[str]]]],
    *,
    freeze_header: bool = True,
    bold_header: bool = True,
    allow_safe_formulas: bool = False,
    kept_as_text: list[str] | None = None,
    link_sheets: bool = True,
) -> bytes:
    """Build a multi-sheet XLSX workbook with optional frozen bold headers and allowlisted formulas.

    With *allow_safe_formulas*, a cell inside the grammar of :mod:`workbook_formulas` becomes a
    formula with its result, and a plain decimal such as 12.50 a number; every other cell is written
    as in a plain workbook. *kept_as_text* receives the addresses of the ``=`` cells that stay text.
    """
    if not isinstance(sheets, list) or not (1 <= len(sheets) <= 16):
        raise ValueError("workbook must contain 1..16 sheets")
    total_chars = 0
    for item in sheets:
        if not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], str):
            raise ValueError("each sheet must be (name, rows)")
        if not _valid_xml(item[0]):
            raise ValueError("invalid sheet title")
        total_chars += _validate_rows(item[1])
        if total_chars > 500_000:
            raise ValueError("workbook text limit exceeded")

    namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    package_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    office_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    used_names: set[str] = set()
    overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    ]
    wb_sheets = []
    wb_rels = []
    parts: dict[str, str] = {}

    sheets = [(_sanitize_sheet_title(raw_title, used_names, idx), rows)
              for idx, (raw_title, rows) in enumerate(sheets, 1)]
    formulas: dict[str, dict[tuple[int, int], tuple[str, Value]]] = {}
    if allow_safe_formulas:
        formulas, kept = _workbook_formulas(sheets, link_sheets=link_sheets)
        if kept_as_text is not None:
            kept_as_text += kept

    for idx, (title, rows) in enumerate(sheets, 1):
        rid = f"rId{idx}"
        overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        wb_sheets.append(f'<sheet name="{escape(title, quote=True)}" sheetId="{idx}" r:id="{rid}"/>')
        wb_rels.append(f'<Relationship Id="{rid}" Type="{office_ns}/worksheet" Target="worksheets/sheet{idx}.xml"/>')
        parts[f"xl/worksheets/sheet{idx}.xml"] = _build_sheet_xml(
            rows,
            namespace=namespace,
            freeze_header=freeze_header,
            bold_header=bold_header,
            formulas=formulas[title] if allow_safe_formulas else None,
        )

    if bold_header:
        style_rid = f"rId{len(sheets) + 1}"
        overrides.append(
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        )
        wb_rels.append(f'<Relationship Id="{style_rid}" Type="{office_ns}/styles" Target="styles.xml"/>')
        parts["xl/styles.xml"] = _styles_xml(namespace)

    ordered_parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(overrides)
            + "</Types>"
        ),
        "_rels/.rels": (
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{package_ns}">'
            f'<Relationship Id="rId1" Type="{office_ns}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{namespace}" xmlns:r="{office_ns}">'
            f'<sheets>{"".join(wb_sheets)}</sheets>'
            + ('<calcPr fullCalcOnLoad="1"/>' if any(formulas.values()) else "")
            + "</workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{package_ns}">'
            f'{"".join(wb_rels)}</Relationships>'
        ),
        **parts,
    }
    return _zip_package({name: content.encode("utf-8") for name, content in ordered_parts.items()})


def create_xlsx(
    rows: list[list[str]],
    *,
    sheet_name: str = "Sheet1",
    freeze_header: bool = False,
    bold_header: bool = False,
    allow_safe_formulas: bool = False,
    kept_as_text: list[str] | None = None,
) -> bytes:
    """Build a single-sheet XLSX, keeping ambiguous values and formulas as text by default.

    The caller's table has no sheet name, so a formula that names a sheet means another table and
    stays text.
    """
    _validate_rows(rows)
    return create_xlsx_workbook(
        [(sheet_name, rows)],
        freeze_header=freeze_header,
        bold_header=bold_header,
        allow_safe_formulas=allow_safe_formulas,
        kept_as_text=kept_as_text,
        link_sheets=False,
    )


def create_xlsx_from_markdown(
    text: str,
    *,
    freeze_header: bool = True,
    bold_header: bool = True,
    allow_safe_formulas: bool = True,
) -> bytes:
    """Extract up to 16 Markdown pipe tables (named by preceding headings) into a multi-sheet XLSX."""
    if not isinstance(text, str) or not text or len(text) > 200_000 or not _valid_xml(text):
        raise ValueError("invalid markdown text")
    lines = text.splitlines()
    sheets: list[tuple[str, list[list[str]]]] = []
    current_heading = ""
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        h_match = _HEADING.match(line)
        if h_match:
            current_heading = h_match.group(2).strip()
            idx += 1
            continue
        if idx + 1 < len(lines) and "|" in line and _TABLE_RULE.match(lines[idx + 1]):
            headers = _cells(line)
            idx += 2
            body: list[list[str]] = []
            while idx < len(lines) and "|" in lines[idx] and lines[idx].strip():
                body.append(_cells(lines[idx]))
                idx += 1
            title = current_heading or f"Sheet{len(sheets) + 1}"
            current_heading = ""
            sheets.append((title, [headers, *body]))
            if len(sheets) >= 16:
                break
            continue
        idx += 1
    if not sheets:
        raise ValueError("no markdown tables found")
    return create_xlsx_workbook(
        sheets,
        freeze_header=freeze_header,
        bold_header=bold_header,
        allow_safe_formulas=allow_safe_formulas,
    )


_PPT_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _pptx_para_xml(text: str, *, level: int = 0, bullet: bool = False, bold: bool = False, sz: int = 1800) -> str:
    lvl = max(0, min(4, int(level)))
    indent_attrs = f' lvl="{lvl}"' if lvl > 0 or bullet else ""
    bullet_xml = '<a:buChar char="&#8226;"/>' if bullet else "<a:buNone/>"
    ppr = f"<a:pPr{indent_attrs}>{bullet_xml}</a:pPr>"
    b_attr = ' b="1"' if bold else ""
    safe = escape(text, quote=False).replace("\r", "&#13;")
    return (
        f"<a:p>{ppr}"
        f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr} dirty="0"/>'
        f'<a:t xml:space="preserve">{safe}</a:t></a:r></a:p>'
    )


_PPTX_TITLE_BOX = (685800, 365125, 10820400, 1143000)
_PPTX_BODY_BOX = (685800, 1600200, 10820400, 4572000)
#: Body text is never shrunk below 8 pt. One bullet of the longest accepted length and 32
#: one-line bullets fit at this scale; much more text than that still runs past its box.
_PPTX_MIN_SCALE = 40
_EMU_PER_POINT = 12700


def _pptx_fit_scale(paragraphs: list[tuple[str, float, int]], width: int, height: int) -> int:
    """The largest font percentage at which *paragraphs* are estimated to fit a text box.

    Each paragraph is ``(text, size in points, indent steps)``; the box is in EMU. There is no
    font to measure with, so widths are averages for Arial and Calibri text, rounded up.
    """
    inner_width = width / _EMU_PER_POINT - 14.4   # PowerPoint's default side insets
    inner_height = height / _EMU_PER_POINT - 7.2  # and its top and bottom ones
    measured = [
        (sum(1.0 if unicodedata.east_asian_width(char) in "WF" else 0.7 if char.isupper() else 0.54
             for char in text), size, indent)
        for text, size, indent in paragraphs
    ]
    for scale in range(100, _PPTX_MIN_SCALE, -1):
        used = 0.0
        for ems, size, indent in measured:
            points = size * scale / 100
            # Wrapping leaves part of a word's width unused at the end of each line.
            line = max(points, 1.0, inner_width - 27 * indent - 1.5 * points)
            used += max(1, math.ceil(ems * points / line)) * points * 1.2
        if used <= inner_height:
            return scale
    return _PPTX_MIN_SCALE


def _pptx_body_pr(paragraphs: list[tuple[str, float, int]], box: tuple[int, int, int, int]) -> str:
    """Text properties that shrink the text into *box* when it would run past its end."""
    scale = _pptx_fit_scale(paragraphs, box[2], box[3])
    attribute = f' fontScale="{scale * 1000}"' if scale < 100 else ""
    return f"<a:bodyPr><a:normAutofit{attribute}/></a:bodyPr>"


def _pptx_box_xml(box: tuple[int, int, int, int]) -> str:
    x, y, cx, cy = box
    return f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm></p:spPr>'


def _pptx_slide_xml(title: str, bullets: list[tuple[int, str]]) -> str:
    title_fit = _pptx_body_pr([(title, 32, 0)], _PPTX_TITLE_BOX)
    body_fit = _pptx_body_pr([(item, 20, lvl + 1) for lvl, item in bullets], _PPTX_BODY_BOX)
    title_para = _pptx_para_xml(title or " ", bullet=False, bold=True, sz=3200)
    if bullets:
        body_paras = "".join(_pptx_para_xml(item, level=lvl, bullet=True, sz=2000) for lvl, item in bullets)
    else:
        body_paras = _pptx_para_xml(" ", bullet=False, sz=2000)
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sld xmlns:a="{_DRAWING_NS}" xmlns:r="{_OFFICE_REL_NS}" xmlns:p="{_PPT_NS}">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/>"
        "<a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
        "<p:sp>"
        '<p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        f"{_pptx_box_xml(_PPTX_TITLE_BOX)}"
        f"<p:txBody>{title_fit}<a:lstStyle/>{title_para}</p:txBody>"
        "</p:sp>"
        + (
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="3" name="Content Placeholder 2"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph idx="1"/></p:nvPr></p:nvSpPr>'
            f"{_pptx_box_xml(_PPTX_BODY_BOX)}"
            f"<p:txBody>{body_fit}<a:lstStyle/>{body_paras}</p:txBody>"
            "</p:sp>"
            if bullets
            else ""
        )
        + "</p:spTree></p:cSld>"
        "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
    )


def _pptx_notes_xml(notes: str) -> str:
    lines = [line.strip() for line in notes.splitlines() if line.strip()] or [" "]
    paras = "".join(_pptx_para_xml(line, bullet=False, sz=1400) for line in lines)
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notes xmlns:a="{_DRAWING_NS}" xmlns:r="{_OFFICE_REL_NS}" xmlns:p="{_PPT_NS}">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/>"
        "<a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
        "<p:sp>"
        '<p:nvSpPr><p:cNvPr id="2" name="Notes Placeholder 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        "<p:spPr/>"
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody>"
        "</p:sp></p:spTree></p:cSld></p:notes>"
    )


def _pptx_minimal_master_parts() -> dict[str, str]:
    return {
        "ppt/slideMasters/slideMaster1.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldMaster xmlns:a="{_DRAWING_NS}" xmlns:r="{_OFFICE_REL_NS}" xmlns:p="{_PPT_NS}">'
            "<p:cSld><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/>"
            "<a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
            "</p:spTree></p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
            "</p:sldMaster>"
        ),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PACKAGE_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            f'<Relationship Id="rId2" Type="{_OFFICE_REL_NS}/theme" Target="../theme/theme1.xml"/>'
            "</Relationships>"
        ),
        "ppt/slideLayouts/slideLayout1.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldLayout xmlns:a="{_DRAWING_NS}" xmlns:r="{_OFFICE_REL_NS}" xmlns:p="{_PPT_NS}" type="obj" preserve="1">'
            "<p:cSld name=\"Title and Content\"><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/>"
            "<a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
            "</p:spTree></p:cSld>"
            "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"
        ),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PACKAGE_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
            "</Relationships>"
        ),
        "ppt/theme/theme1.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<a:theme xmlns:a="{_DRAWING_NS}" name="Nerva Theme"><a:themeElements>'
            '<a:clrScheme name="Office">'
            '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
            '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
            '<a:dk2><a:srgbClr val="1F497D"/></a:dk2><a:lt2><a:srgbClr val="EEECE1"/></a:lt2>'
            '<a:accent1><a:srgbClr val="4F81BD"/></a:accent1><a:accent2><a:srgbClr val="C0504D"/></a:accent2>'
            '<a:accent3><a:srgbClr val="9BBB59"/></a:accent3><a:accent4><a:srgbClr val="8064A2"/></a:accent4>'
            '<a:accent5><a:srgbClr val="4BACC6"/></a:accent5><a:accent6><a:srgbClr val="F79646"/></a:accent6>'
            '<a:hlink><a:srgbClr val="0000FF"/></a:hlink><a:folHlink><a:srgbClr val="800080"/></a:folHlink>'
            "</a:clrScheme>"
            '<a:fontScheme name="Office">'
            '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
            '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
            "</a:fontScheme>"
            '<a:fmtScheme name="Office"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
            '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
            "<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>"
            '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>'
            "</a:themeElements></a:theme>"
        ),
    }


def create_pptx(slides: list[dict[str, object]]) -> bytes:
    """Build a zero-dependency PresentationML (.pptx) deck from bounded slide dicts."""
    if not isinstance(slides, list) or not (1 <= len(slides) <= 64):
        raise ValueError("presentation must contain 1..64 slides")

    normalized: list[tuple[str, list[tuple[int, str]], str]] = []
    total_chars = 0
    for item in slides:
        if not isinstance(item, dict):
            raise ValueError("each slide must be a mapping")
        raw_title = item.get("title", "")
        raw_bullets = item.get("bullets", [])
        raw_notes = item.get("notes", "")
        if not isinstance(raw_title, str) or len(raw_title) > 512 or not _valid_xml(raw_title):
            raise ValueError("invalid slide title")
        if not isinstance(raw_bullets, list) or len(raw_bullets) > 32:
            raise ValueError("slide bullets must be a list of at most 32 items")
        if not isinstance(raw_notes, str) or len(raw_notes) > 8192 or not _valid_xml(raw_notes):
            raise ValueError("invalid speaker notes")
        title = raw_title.strip()
        parsed_bullets: list[tuple[int, str]] = []
        for b in raw_bullets:
            if isinstance(b, tuple) and len(b) == 2 and isinstance(b[0], int) and isinstance(b[1], str):
                lvl, btxt = max(0, min(4, b[0])), b[1]
            elif isinstance(b, str):
                stripped = b.lstrip(" ")
                lvl = min(4, (len(b) - len(stripped)) // 2)
                btxt = stripped.removeprefix("- ").removeprefix("* ").strip()
            else:
                raise ValueError("invalid slide bullet item")
            if not btxt or len(btxt) > 2048 or not _valid_xml(btxt):
                raise ValueError("invalid slide bullet text")
            parsed_bullets.append((lvl, btxt))
            total_chars += len(btxt)
        notes = raw_notes.strip()
        if not title and not parsed_bullets and not notes:
            raise ValueError("slide must contain a title, bullets, or notes")
        total_chars += len(title) + len(notes)
        if total_chars > 200_000:
            raise ValueError("presentation text limit exceeded")
        normalized.append((title, parsed_bullets, notes))

    overrides = [
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>',
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>',
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>',
        '<Override PartName="/ppt/theme/theme1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>',
    ]
    pres_rels = [
        f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
        f'<Relationship Id="rId2" Type="{_OFFICE_REL_NS}/theme" Target="theme/theme1.xml"/>',
    ]
    sld_ids = []
    parts: dict[str, str] = _pptx_minimal_master_parts()

    for idx, (title, bullets, notes) in enumerate(normalized, 1):
        rid = f"rId{idx + 2}"
        sld_ids.append(f'<p:sldId id="{255 + idx}" r:id="{rid}"/>')
        pres_rels.append(f'<Relationship Id="{rid}" Type="{_OFFICE_REL_NS}/slide" Target="slides/slide{idx}.xml"/>')
        overrides.append(
            f'<Override PartName="/ppt/slides/slide{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        )
        parts[f"ppt/slides/slide{idx}.xml"] = _pptx_slide_xml(title, bullets)
        slide_rels = [
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        ]
        if notes:
            slide_rels.append(
                f'<Relationship Id="rId2" Type="{_OFFICE_REL_NS}/notesSlide" Target="../notesSlides/notesSlide{idx}.xml"/>'
            )
            overrides.append(
                f'<Override PartName="/ppt/notesSlides/notesSlide{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
            )
            parts[f"ppt/notesSlides/notesSlide{idx}.xml"] = _pptx_notes_xml(notes)
            parts[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<Relationships xmlns="{_PACKAGE_REL_NS}">'
                f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/slide" Target="../slides/slide{idx}.xml"/>'
                "</Relationships>"
            )
        parts[f"ppt/slides/_rels/slide{idx}.xml.rels"] = (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PACKAGE_REL_NS}">{"".join(slide_rels)}</Relationships>'
        )

    ordered_parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(overrides)
            + "</Types>"
        ),
        "_rels/.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PACKAGE_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>"
        ),
        "ppt/presentation.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:presentation xmlns:a="{_DRAWING_NS}" xmlns:r="{_OFFICE_REL_NS}" xmlns:p="{_PPT_NS}">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            f'<p:sldIdLst>{"".join(sld_ids)}</p:sldIdLst>'
            '<p:sldSz cx="12192000" cy="6858000" type="screen16x9"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PACKAGE_REL_NS}">{"".join(pres_rels)}</Relationships>'
        ),
        **parts,
    }
    return _zip_package({name: content.encode("utf-8") for name, content in ordered_parts.items()})


def create_pptx_from_markdown(text: str) -> bytes:
    """Convert bounded Markdown into a 1..64 slide PresentationML (.pptx) deck."""
    if not isinstance(text, str) or not text.strip() or len(text) > 65536 or not _valid_xml(text):
        raise ValueError("invalid presentation markdown text")

    slides: list[dict[str, object]] = []
    title = ""
    bullets: list[tuple[int, str]] = []
    notes_lines: list[str] = []
    in_notes = False

    def flush_slide() -> None:
        nonlocal title, bullets, notes_lines, in_notes
        if title or bullets or notes_lines:
            slides.append({
                "title": title or f"Slide {len(slides) + 1}",
                "bullets": list(bullets[:32]),
                "notes": "\n".join(notes_lines)[:8192],
            })
        title = ""
        bullets = []
        notes_lines = []
        in_notes = False

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _HRULE.match(raw_line):
            flush_slide()
            if len(slides) >= 64:
                break
            continue
        h_match = _HEADING.match(raw_line)
        if h_match:
            lvl = len(h_match.group(1))
            heading_txt = h_match.group(2).strip()
            if lvl >= 3 and heading_txt.lower() in ("speaker notes", "notes", "note"):
                in_notes = True
                continue
            if lvl <= 2:
                if title or bullets or notes_lines:
                    flush_slide()
                    if len(slides) >= 64:
                        break
                title = heading_txt[:512]
                in_notes = False
                continue
            bullets.append((0, heading_txt[:2048]))
            continue
        q_match = _BLOCKQUOTE.match(raw_line)
        if q_match:
            q_body = q_match.group(1).strip()
            if q_body:
                cleaned_note = re.sub(r"^(?:speaker\s+notes?|notes?)\s*:\s*", "", q_body, flags=re.IGNORECASE)
                notes_lines.append((cleaned_note or q_body)[:2048])
            continue
        if in_notes:
            notes_lines.append(stripped.lstrip("-*+ ").strip()[:2048])
            continue
        l_match = _LIST.match(raw_line)
        if l_match:
            indent_lvl = min(4, len(l_match.group(1).expandtabs(2)) // 2)
            body_txt = l_match.group(4).strip()[:2048]
            if body_txt:
                bullets.append((indent_lvl, body_txt))
            continue
        bullets.append((0, stripped[:2048]))

    if len(slides) < 64:
        flush_slide()
    if not slides:
        raise ValueError("no slide content found")
    return create_pptx(slides[:64])


_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_CELL_ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_EDIT_LIMITS = ArchiveLimits(max_members=512, max_bytes=32 * 1024 * 1024)
_MAX_EDIT_INPUT = 8 * 1024 * 1024
_MAX_XML_PART = 8 * 1024 * 1024
_MAX_XML_NODES = 200_000
_MAX_XML_DEPTH = 128


def _edit_xml(data: bytes):
    if len(data) > _MAX_XML_PART:
        raise ValueError("Office XML part is too large to edit")
    from lxml import etree as ET

    try:
        parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                              recover=False, huge_tree=False, remove_comments=False, remove_pis=False)
        root = ET.fromstring(data, parser=parser)
    except Exception as exc:
        raise ValueError("Office XML is malformed or unsafe") from exc
    if root.getroottree().docinfo.doctype:
        raise ValueError("Office XML DTD declarations are not allowed")
    count = 0
    stack = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node.tag, str):
            continue  # XML comments and processing instructions are not elements.
        count += 1
        if count > _MAX_XML_NODES or depth > _MAX_XML_DEPTH:
            raise ValueError("Office XML is too complex to edit")
        stack.extend((child, depth + 1) for child in node)
    return root


def _xml_bytes(root) -> bytes:
    from lxml import etree as ET

    return ET.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True)


def _edit_package(data: bytes, kind: str) -> dict[str, bytes]:
    if type(data) is not bytes or not data.startswith(b"PK\x03\x04") or len(data) > _MAX_EDIT_INPUT:
        raise ValueError("Supply a bounded DOCX, XLSX, or PPTX file")
    try:
        with tempfile.TemporaryDirectory(prefix="nerva-office-edit-") as temporary:
            root = Path(temporary)
            names = extract_zip_bytes(data, root, limits=_EDIT_LIMITS)
            parts = {"/".join(name): (root.joinpath(*name)).read_bytes()
                     for name in names if (root.joinpath(*name)).is_file()}
    except (ArchiveRejected, OSError) as exc:
        raise ValueError("Office package is malformed or unsafe") from exc
    if ("[Content_Types].xml" not in parts or "_rels/.rels" not in parts
            or (kind == "docx" and "word/document.xml" not in parts)
            or (kind == "xlsx" and ("xl/workbook.xml" not in parts
                                    or "xl/_rels/workbook.xml.rels" not in parts))
            or (kind == "pptx" and ("ppt/presentation.xml" not in parts
                                    or "ppt/_rels/presentation.xml.rels" not in parts))):
        raise ValueError("Office package is missing required parts")
    types = None
    for name, content in parts.items():
        lower = name.lower()
        if ("vbaproject" in lower or "activex" in lower or "embedding" in lower
                or "externallink" in lower or "_xmlsignatures" in lower or lower.endswith(".bin")):
            raise ValueError("Office active content cannot be edited safely")
        xml_root = _edit_xml(content) if lower.endswith((".xml", ".rels")) else None
        if name == "[Content_Types].xml":
            types = xml_root
        if lower.endswith(".rels"):
            rels = xml_root
            if rels.tag != f"{{{_PACKAGE_REL_NS}}}Relationships":
                raise ValueError("Office relationships are malformed")
            for relation in rels:
                if not isinstance(relation.tag, str):
                    continue
                if relation.tag != f"{{{_PACKAGE_REL_NS}}}Relationship":
                    raise ValueError("Office relationships are malformed")
                target = relation.get("Target", "")
                mode = relation.get("TargetMode", "").lower()
                if mode not in ("", "internal", "external"):
                    raise ValueError("Office relationships are malformed")
                external = mode == "external"
                if external:
                    uri = urlsplit(target)
                    passive = (relation.get("Type") == f"{_OFFICE_REL_NS}/hyperlink"
                               and uri.scheme in ("http", "https", "mailto")
                               and bool(uri.netloc if uri.scheme in ("http", "https") else uri.path)
                               and not any(char in target for char in "\r\n\x00"))
                    if passive:
                        continue
                if external or ":" in target or target.startswith(("//", "\\\\")):
                    raise ValueError("Office package has an external relationship")
    if types.tag != "{http://schemas.openxmlformats.org/package/2006/content-types}Types":
        raise ValueError("Office package has invalid content types")
    overrides = []
    for part in types:
        if not isinstance(part.tag, str):
            continue
        if part.tag == "{http://schemas.openxmlformats.org/package/2006/content-types}Override":
            overrides.append(part)
        elif part.tag != "{http://schemas.openxmlformats.org/package/2006/content-types}Default":
            raise ValueError("Office package has invalid content types")
        content_type = part.get("ContentType")
        if not content_type:
            raise ValueError("Office package has invalid content types")
        if any(marker in content_type.casefold() for marker in
               ("macroenabled", "activex", "oleobject", "vbaproject")):
            raise ValueError("Office active content cannot be edited safely")
    declared = {part.get("PartName"): part.get("ContentType") for part in overrides}
    main = (
        "/word/document.xml"
        if kind == "docx"
        else "/ppt/presentation.xml"
        if kind == "pptx"
        else "/xl/workbook.xml"
    )
    expected = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
        if kind == "docx"
        else "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
        if kind == "pptx"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    )
    if declared.get(main) != expected or sum(part.get("PartName") == main for part in overrides) != 1:
        raise ValueError("Office package declares the wrong document type")
    return parts


def _write_edited_package(parts: dict[str, bytes]) -> bytes:
    return _zip_package(parts)


def _replace_docx(parts: dict[str, bytes], target: str, replacement: str) -> None:
    root = _edit_xml(parts["word/document.xml"])
    paragraph_tag = f"{{{_WORD_NS}}}p"
    text_tag = f"{{{_WORD_NS}}}t"
    hit = None
    for paragraph in root.iter(paragraph_tag):
        nodes = list(paragraph.iter(text_tag))
        joined = "".join(node.text or "" for node in nodes)
        at = joined.find(target)
        if at >= 0:
            if hit is not None or joined.find(target, at + 1) >= 0:
                raise ValueError("Select a unique text match in one document paragraph")
            hit = (paragraph, nodes, at)
    if hit is None:
        raise ValueError("Select a unique text match in one document paragraph")
    paragraph, nodes, at = hit
    for child in paragraph:
        if child.tag == f"{{{_WORD_NS}}}pPr":
            continue
        if child.tag != f"{{{_WORD_NS}}}r" or any(
                node.tag not in (f"{{{_WORD_NS}}}rPr", text_tag) for node in child):
            raise ValueError("Selected paragraph contains non-text content")
    stop = at + len(target)
    cursor = 0
    inserted = False
    for node in nodes:
        text = node.text or ""
        end = cursor + len(text)
        if end > at and cursor < stop:
            left = text[:max(0, at - cursor)]
            right = text[max(0, stop - cursor):]
            node.text = left + (replacement if not inserted else "") + right
            inserted = True
            if node.text and (node.text[0].isspace() or node.text[-1].isspace()):
                node.set(_XML_SPACE, "preserve")
        cursor = end
    parts["word/document.xml"] = _xml_bytes(root)


def _address(value: str) -> tuple[int, int]:
    match = _CELL_ADDRESS.fullmatch(value.upper()) if isinstance(value, str) else None
    if match is None:
        raise ValueError("Select an A1 cell address")
    column = 0
    for char in match.group(1):
        column = column * 26 + ord(char) - 64
    row = int(match.group(2))
    if column > 16_384 or row > 1_048_576:
        raise ValueError("Cell address is outside the worksheet")
    return column, row


class _NoCells(ValueError):
    """A sheet that holds a chart and no cells."""


def _sheet_part(parts: dict[str, bytes], sheet: str | None) -> str:
    workbook = _edit_xml(parts["xl/workbook.xml"])
    sheets = list(workbook.iter(f"{{{_SHEET_NS}}}sheet"))
    selected = [row for row in sheets if row.get("name") == sheet] if sheet is not None else sheets
    if len(selected) != 1:
        raise ValueError("Select one existing sheet by name")
    relation_id = selected[0].get(f"{{{_OFFICE_REL_NS}}}id")
    rels = _edit_xml(parts["xl/_rels/workbook.xml.rels"])
    matches = [rel for rel in rels.iter(f"{{{_PACKAGE_REL_NS}}}Relationship")
               if rel.get("Id") == relation_id and rel.get("Type") == f"{_OFFICE_REL_NS}/worksheet"]
    if len(matches) != 1:
        chart = any(rel.get("Id") == relation_id and rel.get("Type") == f"{_OFFICE_REL_NS}/chartsheet"
                    for rel in rels.iter(f"{{{_PACKAGE_REL_NS}}}Relationship"))
        raise (_NoCells if chart else ValueError)("Selected sheet has no safe worksheet part")
    target = matches[0].get("Target", "")
    if target.startswith("/xl/"):
        name = target[1:]
    elif target and not target.startswith("/") and ".." not in target.split("/"):
        name = "xl/" + target
    else:
        raise ValueError("Selected sheet has no safe worksheet part")
    if name not in parts or not name.startswith("xl/worksheets/"):
        raise ValueError("Selected sheet has no safe worksheet part")
    return name


def _replace_xlsx(parts: dict[str, bytes], target: str, replacement: str,
                  sheet: str | None, formula_mode: bool = False) -> None:
    from lxml import etree as ET

    column, row = _address(target)
    address = target.upper()
    name = _sheet_part(parts, sheet)
    root = _edit_xml(parts[name])
    cell_tag = f"{{{_SHEET_NS}}}c"
    matches = [cell for cell in root.iter(cell_tag) if cell.get("r") == address]
    if len(matches) != 1:
        raise ValueError("Select one existing cell")
    for merged in root.iter(f"{{{_SHEET_NS}}}mergeCell"):
        endpoints = (merged.get("ref") or "").split(":")
        if len(endpoints) != 2:
            raise ValueError("Worksheet has an unsafe merged range")
        first, last = _address(endpoints[0]), _address(endpoints[1])
        if first[0] <= column <= last[0] and first[1] <= row <= last[1]:
            raise ValueError("Merged cells cannot be edited safely")
    for formula in root.iter(f"{{{_SHEET_NS}}}f"):
        if formula.get("t") in ("shared", "array", "dataTable"):
            raise ValueError("Shared or array formulas cannot be edited safely")
    cell = matches[0]
    sheets = _sheet_titles(parts)
    formula = _safe_formula(replacement, sheets) if formula_mode else None
    if formula_mode and formula is None:
        raise ValueError("Formula is outside the safe formula grammar")
    existing_formula = cell.find(f"{{{_SHEET_NS}}}f")
    if existing_formula is not None and (
            not formula_mode or existing_formula.attrib or
            _safe_formula("=" + (existing_formula.text or ""), sheets) is None):
        raise ValueError("Formula cell cannot be edited safely")
    if formula_mode and "xl/calcChain.xml" in parts:
        raise ValueError("Formula calculation chain cannot be edited safely")
    allowed_children = {f"{{{_SHEET_NS}}}v", f"{{{_SHEET_NS}}}is"}
    if existing_formula is not None:
        allowed_children.add(f"{{{_SHEET_NS}}}f")
    if set(cell.attrib) - {"r", "s", "t"} or any(
            child.tag not in allowed_children for child in cell):
        raise ValueError("Formula or structured cell cannot be edited safely")
    if cell.find(f"{{{_SHEET_NS}}}is/{{{_SHEET_NS}}}r") is not None:
        raise ValueError("Rich text cell cannot be edited safely")
    was_text = cell.get("t", "n") != "n"
    for child in list(cell):
        cell.remove(child)
    if formula is not None:
        cell.attrib.pop("t", None)
        ET.SubElement(cell, f"{{{_SHEET_NS}}}f").text = formula_text(formula)
    elif number := (replacement if _number(replacement) else None if was_text else _decimal(replacement)):
        cell.attrib.pop("t", None)
        ET.SubElement(cell, f"{{{_SHEET_NS}}}v").text = number
    else:
        cell.set("t", "inlineStr")
        inline = ET.SubElement(cell, f"{{{_SHEET_NS}}}is")
        text = ET.SubElement(inline, f"{{{_SHEET_NS}}}t")
        text.set(_XML_SPACE, "preserve")
        text.text = _OOXML_ESCAPE.sub("_x005F_", replacement)
    parts[name] = _xml_bytes(root)
    _refresh_results(parts, sheets, (sheet or next(iter(sheets.values())), column, row))


def _sheet_titles(parts: dict[str, bytes]) -> dict[str, str]:
    workbook = _edit_xml(parts["xl/workbook.xml"])
    return sheet_index(sheet.get("name") or "" for sheet in workbook.iter(f"{{{_SHEET_NS}}}sheet"))


def _stored_value(cell) -> Value:
    """What a cell without a formula holds, as :func:`calculate` reads it."""
    kind = cell.get("t") or "n"
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(f"{{{_SHEET_NS}}}t"))
    text = cell.findtext(f"{{{_SHEET_NS}}}v")
    if not text:
        return None
    if kind == "e":
        return FormulaError(text)
    if kind != "n":
        return text if kind == "str" else OpaqueText(text)
    try:
        return float(text)
    except ValueError:
        return OpaqueText(text)


#: The most cells that the formulas with many results may cover.
_MAX_SPREAD_CELLS = 1_000_000


def _shared_formulas(root) -> dict[str, tuple[int, int, str]]:
    """The formulas that a program stored once for a range: where each was written, and its text."""
    found = {}
    for cell in root.iter(f"{{{_SHEET_NS}}}c"):
        formula = cell.find(f"{{{_SHEET_NS}}}f")
        if formula is not None and formula.get("t") == "shared" and formula.text and formula.get("si"):
            with contextlib.suppress(ValueError):
                found[formula.get("si")] = (*_address(cell.get("r") or ""), formula.text)
    return found


def _formula_of(formula, key: Cell, shared: dict[str, tuple[int, int, str]],
                sheets: dict[str, str]) -> tuple[Node | None, list | None]:
    """The formula of the cell *key* as Nerva works it out, or None and the cells it may read (None: any)."""
    kind, text = formula.get("t") or "normal", formula.text or ""
    if kind == "dataTable":
        return None, None
    if kind == "array":
        return None, named_areas(text, key[0], sheets)
    if kind == "shared":
        if formula.get("si") not in shared:
            return None, None
        column, row, text = shared[formula.get("si")]
        right, down = key[1] - column, key[2] - row
    else:
        right = down = 0
    node = _safe_formula("=" + text, sheets)
    if node is None:
        return None, named_areas(text, key[0], sheets, right, down)
    try:
        return shifted(node, right, down), None
    except FormulaError:
        return None, None


def _refresh_results(parts: dict[str, bytes], sheets: dict[str, str], edited: Cell) -> None:
    """Work out the stored results again after an edit.

    A result Nerva cannot work out stays as it was, unless it rests on the *edited* cell, or may: that one is
    taken out, and so is each that rests on it. The workbook asks for a full calculation on opening:
    Excel does it, LibreOffice shows the results stored here unless it is set to calculate, and calculates
    those that are not here.
    """
    from lxml import etree as ET

    workbook = _edit_xml(parts["xl/workbook.xml"])
    settings = workbook.find(f"{{{_SHEET_NS}}}calcPr")
    if settings is not None and settings.get("fullCalcOnLoad") != "1":
        settings.set("fullCalcOnLoad", "1")
        parts["xl/workbook.xml"] = _xml_bytes(workbook)
    cells: dict[Cell, Value] = {}
    formulas: dict[Cell, Node] = {}
    others: dict[Cell, list | None] = {}       # the formulas Nerva cannot work out, and what each reads
    elements = {}
    roots = {}
    looked = 0
    for title in sheets.values():
        try:
            name = _sheet_part(parts, title)
        except _NoCells:
            continue
        except ValueError:
            return  # a part that is not safe to read
        roots[name] = root = _edit_xml(parts[name])
        shared, spread = _shared_formulas(root), []
        for cell in root.iter(f"{{{_SHEET_NS}}}c"):
            try:
                key = (title, *_address(cell.get("r") or ""))
            except ValueError:
                return
            elements[key] = (name, cell)
            formula = cell.find(f"{{{_SHEET_NS}}}f")
            if formula is None:
                cells[key] = _stored_value(cell)
                continue
            node, reads = _formula_of(formula, key, shared, sheets)
            if node is not None:
                formulas[key] = node
            else:
                others[key] = reads
                if formula.get("t") in ("array", "dataTable"):
                    spread.append((key, formula.get("ref") or ""))
        for key, ref in spread:                 # one formula whose results lie in all these cells
            try:
                (left, top), (right, bottom) = _address(ref.split(":")[0]), _address(ref.split(":")[-1])
            except ValueError:
                return
            looked += (right - left + 1) * (bottom - top + 1)
            if looked > _MAX_SPREAD_CELLS:
                return
            for at in ((title, column, row) for row in range(top, bottom + 1) for column in range(left, right + 1)):
                if at in elements and at not in formulas:
                    others.setdefault(at, others[key])
    changed = set()
    outdated = dependents(formulas, edited, others) if others else None
    for key in others:
        cells[key] = NotCalculated() if key in outdated else _stored_value(elements[key][1])
    results = calculate(cells, formulas)
    if outdated is None:
        left = any(isinstance(result, NotCalculated) for result in results.values())
        outdated = dependents(formulas, edited) if left else set()
    results.update({key: NotCalculated() for key in others if key in outdated})
    for key, result in results.items():
        name, cell = elements[key]
        if isinstance(result, NotCalculated) and key not in outdated:
            continue
        kind, cached = _cached_value(result) or ("n", "")
        stored = cell.find(f"{{{_SHEET_NS}}}v")
        before = _stored_value(cell)
        if before == result and type(before) is type(result):
            continue
        changed.add(name)
        cell.attrib.pop("t", None)
        if kind != "n":
            cell.set("t", kind)
        if stored is not None:
            cell.remove(stored)
        if cached:
            ET.SubElement(cell, f"{{{_SHEET_NS}}}v").text = cached
    for name in changed:
        parts[name] = _xml_bytes(roots[name])


def _slide_parts(parts: dict[str, bytes], slide_selector: str | None) -> list[str]:
    presentation = _edit_xml(parts["ppt/presentation.xml"])
    rels = _edit_xml(parts["ppt/_rels/presentation.xml.rels"])
    rel_map = {
        rel.get("Id"): rel.get("Target", "")
        for rel in rels.iter(f"{{{_PACKAGE_REL_NS}}}Relationship")
        if rel.get("Type") == f"{_OFFICE_REL_NS}/slide"
    }
    ordered: list[str] = []
    for sld_id in presentation.iter(f"{{{_PPT_NS}}}sldId"):
        rid = sld_id.get(f"{{{_OFFICE_REL_NS}}}id")
        raw_target = rel_map.get(rid, "")
        if raw_target.startswith("/ppt/"):
            name = raw_target[1:]
        elif raw_target and not raw_target.startswith("/") and ".." not in raw_target.split("/"):
            name = "ppt/" + raw_target
        else:
            raise ValueError("Presentation slide has no safe slide part")
        if name not in parts or not name.startswith("ppt/slides/"):
            raise ValueError("Presentation slide has no safe slide part")
        ordered.append(name)
    if not ordered:
        raise ValueError("Presentation has no editable slides")
    if slide_selector is None:
        return ordered
    label = slide_selector.strip()
    match = re.match(r"^(?:slide\s+)?(\d+)(?:\s*[:—\-].*)?$", label, re.IGNORECASE)
    if match is None:
        raise ValueError("Select an existing slide (for example, 'Slide 1')")
    idx_num = int(match.group(1))
    if not (1 <= idx_num <= len(ordered)):
        raise ValueError("Select an existing slide")
    return [ordered[idx_num - 1]]


def _pptx_number(text: str | None) -> int | None:
    return int(text) if text and len(text) <= 9 and text.isdecimal() else None


def _pptx_shape_fit(root, paragraph):
    """The ``normAutofit`` element of the shape holding *paragraph* and the scale estimated for it.

    ``None`` when the shape does not shrink its text, or when the slide itself does not state its
    box and font sizes, or states insets, line spacing or breaks the estimate does not know.
    """
    def tag(name: str) -> str:
        return f"{{{_DRAWING_NS}}}{name}"

    body = paragraph.getparent()
    shape = body.getparent() if body is not None else None
    tree = root.find(f"{{{_PPT_NS}}}cSld/{{{_PPT_NS}}}spTree")
    if tree is None or shape is None or shape.getparent() is not tree:
        return None
    fit = body.find(f"{tag('bodyPr')}/{tag('normAutofit')}")
    extent = shape.find(f"{{{_PPT_NS}}}spPr/{tag('xfrm')}/{tag('ext')}")
    if fit is None or extent is None or fit.getparent().attrib or fit.get("lnSpcReduction"):
        return None
    width, height = _pptx_number(extent.get("cx")), _pptx_number(extent.get("cy"))
    if not width or not height:
        return None
    paragraphs = []
    for item in body.iter(tag("p")):
        sizes = [_pptx_number(run.get("sz")) for run in item.iter(tag("rPr"))]
        properties = item.find(tag("pPr"))
        if (not sizes or not all(sizes) or len(sizes) != sum(1 for _ in item.iter(tag("r")))
                or properties is None
                or any(next(item.iter(tag(name)), None) is not None
                       for name in ("lnSpc", "spcBef", "spcAft", "br", "fld"))):
            return None
        steps = _pptx_number(properties.get("lvl", "0")) or 0
        if properties.find(tag("buChar")) is not None:
            steps += 1
        text = "".join(node.text or "" for node in item.iter(tag("t")))
        paragraphs.append((text, max(sizes) / 100, steps))
    return fit, _pptx_fit_scale(paragraphs, width, height)


def _replace_pptx(parts: dict[str, bytes], target: str, replacement: str,
                  slide: str | None) -> None:
    candidate_parts = _slide_parts(parts, slide)
    paragraph_tag = f"{{{_DRAWING_NS}}}p"
    text_tag = f"{{{_DRAWING_NS}}}t"
    hit = None
    for part_name in candidate_parts:
        root = _edit_xml(parts[part_name])
        for paragraph in root.iter(paragraph_tag):
            nodes = list(paragraph.iter(text_tag))
            joined = "".join(node.text or "" for node in nodes)
            at = joined.find(target)
            if at >= 0:
                if hit is not None or joined.find(target, at + 1) >= 0:
                    raise ValueError("Select a unique text match in one slide paragraph")
                hit = (part_name, root, paragraph, nodes, at)
    if hit is None:
        raise ValueError("Select a unique text match in one slide paragraph")
    part_name, root, paragraph, nodes, at = hit
    allowed_para_children = {
        f"{{{_DRAWING_NS}}}pPr",
        f"{{{_DRAWING_NS}}}endParaRPr",
        f"{{{_DRAWING_NS}}}r",
    }
    for child in paragraph:
        if child.tag in (f"{{{_DRAWING_NS}}}pPr", f"{{{_DRAWING_NS}}}endParaRPr"):
            continue
        if child.tag not in allowed_para_children or any(
            node.tag not in (f"{{{_DRAWING_NS}}}rPr", text_tag) for node in child
        ):
            raise ValueError("Selected slide paragraph contains non-text content")
    was = _pptx_shape_fit(root, paragraph)
    stop = at + len(target)
    cursor = 0
    inserted = False
    for node in nodes:
        text = node.text or ""
        end = cursor + len(text)
        if end > at and cursor < stop:
            left = text[:max(0, at - cursor)]
            right = text[max(0, stop - cursor):]
            node.text = left + (replacement if not inserted else "") + right
            inserted = True
            if node.text and (node.text[0].isspace() or node.text[-1].isspace()):
                node.set(_XML_SPACE, "preserve")
        cursor = end
    # PowerPoint applies the stored scale on open and works out a new one only when it edits the
    # text itself. A scale that is not this file's own estimate was measured by another program,
    # with fonts and master spacing unknown here, and is kept.
    if was and was[0].get("fontScale", "100000") == str(was[1] * 1000):
        fit, scale = _pptx_shape_fit(root, paragraph)
        if scale < 100:
            fit.set("fontScale", str(scale * 1000))
        else:
            fit.attrib.pop("fontScale", None)
    parts[part_name] = _xml_bytes(root)


def edit_office(data: bytes, kind: str, target: str, replacement: str,
                sheet: str | None = None, formula_mode: bool = False) -> bytes:
    """Edit one exact DOCX/PPTX paragraph match or one XLSX cell in a bounded OOXML package."""
    if kind not in ("docx", "xlsx", "pptx"):
        raise ValueError("Choose docx, xlsx, or pptx")
    if type(formula_mode) is not bool or (formula_mode and kind != "xlsx"):
        raise ValueError("Formula mode is only available for Excel")
    if (not isinstance(replacement, str) or not _valid_xml(replacement)
            or (kind in ("docx", "pptx") and (len(replacement) > 65_536
                                              or any(char in replacement for char in "\t\n\r")))
            or (kind == "xlsx" and (len(replacement) > 32_767
                                    or len(replacement.encode("utf-16-le")) > 65_534))):
        raise ValueError("Replacement text is invalid or too long")
    if kind == "docx" and (not isinstance(target, str) or not target or len(target) > 8_192
                            or sheet is not None):
        raise ValueError("Select text in one document paragraph")
    if kind == "pptx":
        if not isinstance(target, str) or not target or len(target) > 8_192:
            raise ValueError("Select text in one slide paragraph")
        if sheet is not None and (not isinstance(sheet, str) or not sheet.strip() or len(sheet) > 200):
            raise ValueError("Select an existing slide")
    if kind == "xlsx" and sheet is not None and (
        not isinstance(sheet, str) or not sheet or len(sheet) > 31
    ):
        raise ValueError("Select one existing sheet by name")
    parts = _edit_package(data, kind)
    if kind == "docx":
        _replace_docx(parts, target, replacement)
    elif kind == "pptx":
        _replace_pptx(parts, target, replacement, sheet)
    else:
        _replace_xlsx(parts, target, replacement, sheet, formula_mode)
    return _write_edited_package(parts)
