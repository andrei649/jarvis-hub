"""Documents as offices and scanners make them, built in code: each test says exactly what a file holds.

:func:`pdf` takes one :class:`Page` for each page. A picture stands on it in one of the ways that
real programs use: drawn directly, inside a form (print-to-PDF drivers), a form inside a form, in
strips (scanners), or written into the page's own content (fax software).
"""
from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field

from tests.fixtures.workspace import samples

_OLE = bytes.fromhex("d0cf11e0a1b11ae1")
WIDTH, HEIGHT = 612, 792
FULL = (0, 0, WIDTH, HEIGHT)
LOGO = (500, 740, 80, 30)
PHOTO = (72, 300, 300, 200)
PROSE = ("The committee met on the third of March and went through every open item of the plan. "
         "It asked for a second offer for the roof and for the numbers of the last two winters.")


@dataclass
class Page:
    text: str = ""
    #: (x, y, width, height) and how it is drawn: direct, form, nested, strips or inline
    pictures: list[tuple[tuple[int, int, int, int], str]] = field(default_factory=list)
    hidden: bool = False            # a recognised text layer under a scan
    shapes: int = 0
    resources: bool = True


def scan(text: str = "", *, how: str = "direct", hidden: bool = False) -> Page:
    return Page(text, [(FULL, how)], hidden=hidden)


def _lines(text: str) -> list[str]:
    words, lines = text.split(), [""]
    for word in words:
        if len(lines[-1]) + len(word) > 80:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return lines


def pdf(*pages: Page | str) -> bytes:
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
                            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
                            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
                            b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"]

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    def stream(content: bytes, head: bytes = b"") -> int:
        return add(b"<< " + head + b" /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")

    def form(content: bytes, inner: bytes) -> int:
        return stream(content, b"/Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources << /XObject << " + inner + b" >> >>")

    kids = []
    for page in pages:
        page = Page(page) if isinstance(page, str) else page
        content, named = b"", {}
        for (x, y, w, h), how in page.pictures:
            place = b"q %d 0 0 %d %d %d cm " % (w, h, x, y)
            if how == "inline":
                content += place + b"BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q\n"
            elif how == "strips":
                named[b"/Im0"] = 4
                for strip in range(4):
                    content += b"q %d 0 0 %d %d %d cm /Im0 Do Q\n" % (w, h // 4, x, y + strip * (h // 4))
            else:
                inside = 4
                for _depth in range({"direct": 0, "form": 1, "nested": 2}[how]):
                    inside = form(b"q /X0 Do Q", b"/X0 %d 0 R" % inside)
                named[b"/P%d" % len(named)] = inside
                content += place + b"/P%d Do Q\n" % (len(named) - 1)
        content += b"".join(b"%d %d m %d %d l S\n" % (n, n, n + 90, n * 2) for n in range(page.shapes))
        if page.text:
            content += b"BT /F1 11 Tf %d Tr 72 760 Td 14 TL " % (3 if page.hidden else 0) + b"".join(
                b"(" + samples._pdf_string(line) + b") Tj T* " for line in _lines(page.text)) + b"ET"
        resources = b"/Font << /F1 3 0 R >> /XObject << " + b" ".join(b"%s %d 0 R" % pair for pair in named.items()) + b" >>"
        kids.append(add(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] " % (WIDTH, HEIGHT)
                        + b"/Resources << " + (resources if page.resources else b"") + b" >> /Contents %d 0 R >>" % stream(content)))
    objects[1] = b"<< /Type /Pages /Count %d /Kids [" % len(kids) + b" ".join(b"%d 0 R" % kid for kid in kids) + b"] >>"
    out, offsets = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return bytes(out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start))


# ── slides ───────────────────────────────────────────────────────────────────

_P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
_A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
SLIDE = (12_192_000, 6_858_000)


def slide(title: str = "", body: str = "", *, pictures: list[float] = (), chart: bool = False) -> str:
    """One slide; *pictures* gives the share of it that each picture covers."""
    def words(text: str, kind: str) -> str:
        return (f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="{kind}"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{text}</a:t>'
                "</a:r></a:p></p:txBody></p:sp>") if text else ""

    def frame(share: float) -> str:
        return f'<a:off x="0" y="0"/><a:ext cx="{SLIDE[0]}" cy="{int(SLIDE[1] * share)}"/>'

    shown = "".join(f'<p:pic><p:blipFill><a:blip r:embed="rId9"/></p:blipFill><p:spPr><a:xfrm>{frame(share)}</a:xfrm></p:spPr></p:pic>'
                    for share in pictures)
    if chart:
        shown += (f'<p:graphicFrame><p:xfrm>{frame(0.8)}</p:xfrm><a:graphic><a:graphicData><c:chart r:id="rId8" '
                  'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"/></a:graphicData></a:graphic></p:graphicFrame>')
    return f'<p:sld {_P} {_A} {_R}><p:cSld><p:spTree>{words(title, "title")}{words(body, "body")}{shown}</p:spTree></p:cSld></p:sld>'


def pptx(*slides: str) -> bytes:
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    kinds = "application/vnd.openxmlformats-officedocument.presentationml."
    numbers = range(1, len(slides) + 1)
    return zipped({
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
                               'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
                               f'ContentType="application/xml"/><Override PartName="/ppt/presentation.xml" ContentType="{kinds}'
                               'presentation.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{samples.REL_NS}"><Relationship Id="rId1" Type="{rel}/officeDocument" '
                       'Target="ppt/presentation.xml"/></Relationships>',
        "ppt/presentation.xml": f'<p:presentation {_P} {_R}><p:sldIdLst>' + "".join(
            f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in numbers) + f'</p:sldIdLst><p:sldSz cx="{SLIDE[0]}" cy="{SLIDE[1]}"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{samples.REL_NS}">' + "".join(
            f'<Relationship Id="rId{n}" Type="{rel}/slide" Target="slides/slide{n}.xml"/>' for n in numbers) + "</Relationships>",
        **{f"ppt/slides/slide{n}.xml": text for n, text in zip(numbers, slides, strict=True)}})


def zipped(parts: dict[str, str | bytes]) -> bytes:
    return samples._zip(parts)


def changed(package: bytes, parts: dict[str, str | bytes]) -> bytes:
    """*package* with some of its parts written anew or added."""
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        return zipped({name: archive.read(name) for name in archive.namelist()} | parts)


# ── notebooks, books, old formats ────────────────────────────────────────────

def notebook(*cells: dict, **more) -> bytes:
    return json.dumps({"nbformat": 4, "metadata": {"kernelspec": {"language": "python"}}, "cells": list(cells), **more}).encode()


def old_notebook(*cells: dict) -> bytes:
    """Format 3, before 2015: the cells stand in worksheets."""
    return json.dumps({"nbformat": 3, "metadata": {}, "worksheets": [{"cells": list(cells)}]}).encode()


def code(source: str, *outputs: dict) -> dict:
    return {"cell_type": "code", "source": source, "outputs": list(outputs)}


def shown(**data: str) -> dict:
    return {"output_type": "display_data", "data": {name.replace("_", "/", 1): value for name, value in data.items()}}


def old_office(program: str) -> bytes:
    """The container of Office before 2007, naming the stream of its *program*."""
    return _OLE + b"\x00" * 504 + program.encode("utf-16-le") + b"\x00" * 512


def locked_office() -> bytes:
    """What Office writes for a .docx or .xlsx with a password: an old container around the locked file."""
    return _OLE + b"\x00" * 504 + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 512
