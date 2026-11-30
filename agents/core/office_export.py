"""Local, data-only Word and spreadsheet exports."""

import re
import tempfile
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, extract_zip_bytes

WORD_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
_LIST = re.compile(r"^(\s*)(?:([-*+])|(\d+)\.)\s+(.+)$")
_TASK_BOX = re.compile(r"^\[([ xX])\]\s+(.+)$")
_BLOCKQUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_HRULE = re.compile(r"^\s{0,3}(?:-\s*-\s*-[-\s]*|\*\s*\*\s*\*[\*\s]*)\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?")
_OOXML_ESCAPE = re.compile(r"_(?=[xX][0-9A-Fa-f]{4}_)")
_SAFE_FORMULA = re.compile(
    r"^=\s*(SUM|AVERAGE|MIN|MAX|COUNT|COUNTA|ROUND)\("
    r"([A-Z]{1,3}[1-9][0-9]{0,5}(?::[A-Z]{1,3}[1-9][0-9]{0,5})?"
    r"(?:\s*,\s*(?:[A-Z]{1,3}[1-9][0-9]{0,5}(?::[A-Z]{1,3}[1-9][0-9]{0,5})?|-?[0-9]{1,2}))*)\)\s*$",
    re.IGNORECASE,
)
_BAD_SHEET_CHARS = re.compile(r"[:\\/?*\[\]\x00-\x1f]")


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
    return output.getvalue()


def _number(text: str) -> bool:
    # Excel retains at most 15 significant decimal digits; keep everything else as text.
    return (len(text) <= 18 and bool(_NUMBER.fullmatch(text))
            and len(text.lstrip("-").replace(".", "").lstrip("0")) <= 15
            and text != "-0")


def _safe_formula_expr(text: str) -> str | None:
    match = _SAFE_FORMULA.fullmatch(text)
    if match is None:
        return None
    fn_name = match.group(1).upper()
    args_str = re.sub(r"\s+", "", match.group(2)).upper()
    return f"{fn_name}({args_str})"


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
    allow_safe_formulas: bool,
) -> str:
    cells = []
    widths = [10] * max(map(len, rows))
    for row_num, row in enumerate(rows, 1):
        columns = []
        style_attr = ' s="1"' if (bold_header and row_num == 1) else ""
        for col_num, value in enumerate(row):
            widths[col_num] = max(widths[col_num], min(40, len(value) + 2))
            ref = f"{chr(65 + col_num) if col_num < 26 else chr(64 + col_num // 26) + chr(65 + col_num % 26)}{row_num}"
            formula = _safe_formula_expr(value) if allow_safe_formulas else None
            if formula is not None:
                columns.append(f'<c r="{ref}"{style_attr}><f>{escape(formula, quote=False)}</f></c>')
            elif _number(value):
                columns.append(f'<c r="{ref}"{style_attr}><v>{value}</v></c>')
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


def create_xlsx_workbook(
    sheets: list[tuple[str, list[list[str]]]],
    *,
    freeze_header: bool = True,
    bold_header: bool = True,
    allow_safe_formulas: bool = False,
) -> bytes:
    """Build a multi-sheet XLSX workbook with optional frozen bold headers and allowlisted formulas."""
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

    for idx, (raw_title, rows) in enumerate(sheets, 1):
        title = _sanitize_sheet_title(raw_title, used_names, idx)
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
            allow_safe_formulas=allow_safe_formulas,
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
            f'<sheets>{"".join(wb_sheets)}</sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{package_ns}">'
            f'{"".join(wb_rels)}</Relationships>'
        ),
        **parts,
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in ordered_parts.items():
            archive.writestr(name, content.encode())
    return output.getvalue()


def create_xlsx(
    rows: list[list[str]],
    *,
    sheet_name: str = "Sheet1",
    freeze_header: bool = False,
    bold_header: bool = False,
    allow_safe_formulas: bool = False,
) -> bytes:
    """Build a single-sheet XLSX, keeping ambiguous values and formulas as text by default."""
    _validate_rows(rows)
    return create_xlsx_workbook(
        [(sheet_name, rows)],
        freeze_header=freeze_header,
        bold_header=bold_header,
        allow_safe_formulas=allow_safe_formulas,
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
        raise ValueError("Supply a bounded DOCX or XLSX file")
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
                                    or "xl/_rels/workbook.xml.rels" not in parts))):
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
    main = ("/word/document.xml" if kind == "docx" else "/xl/workbook.xml")
    expected = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                if kind == "docx" else
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
    if declared.get(main) != expected or sum(part.get("PartName") == main for part in overrides) != 1:
        raise ValueError("Office package declares the wrong document type")
    return parts


def _write_edited_package(parts: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return output.getvalue()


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
        raise ValueError("Selected sheet has no safe worksheet part")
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
                  sheet: str | None) -> None:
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
    if set(cell.attrib) - {"r", "s", "t"} or any(
            child.tag not in (f"{{{_SHEET_NS}}}v", f"{{{_SHEET_NS}}}is") for child in cell):
        raise ValueError("Formula or structured cell cannot be edited safely")
    if cell.find(f"{{{_SHEET_NS}}}is/{{{_SHEET_NS}}}r") is not None:
        raise ValueError("Rich text cell cannot be edited safely")
    for child in list(cell):
        cell.remove(child)
    if _number(replacement):
        cell.attrib.pop("t", None)
        ET.SubElement(cell, f"{{{_SHEET_NS}}}v").text = replacement
    else:
        cell.set("t", "inlineStr")
        inline = ET.SubElement(cell, f"{{{_SHEET_NS}}}is")
        text = ET.SubElement(inline, f"{{{_SHEET_NS}}}t")
        text.set(_XML_SPACE, "preserve")
        text.text = _OOXML_ESCAPE.sub("_x005F_", replacement)
    parts[name] = _xml_bytes(root)


def edit_office(data: bytes, kind: str, target: str, replacement: str,
                sheet: str | None = None) -> bytes:
    """Edit one exact DOCX paragraph match or one XLSX cell in a bounded OOXML package."""
    if kind not in ("docx", "xlsx"):
        raise ValueError("Choose docx or xlsx")
    if (not isinstance(replacement, str) or not _valid_xml(replacement)
            or (kind == "docx" and (len(replacement) > 65_536
                                   or any(char in replacement for char in "\t\n\r")))
            or (kind == "xlsx" and (len(replacement) > 32_767
                                   or len(replacement.encode("utf-16-le")) > 65_534))):
        raise ValueError("Replacement text is invalid or too long")
    if kind == "docx" and (not isinstance(target, str) or not target or len(target) > 8_192
                            or sheet is not None):
        raise ValueError("Select text in one document paragraph")
    if kind == "xlsx" and sheet is not None and (not isinstance(sheet, str) or not sheet):
        raise ValueError("Select one existing sheet by name")
    parts = _edit_package(data, kind)
    if kind == "docx":
        _replace_docx(parts, target, replacement)
    else:
        _replace_xlsx(parts, target, replacement, sheet)
    return _write_edited_package(parts)
