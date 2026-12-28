"""H444: the same document gives the same words, the same named gaps and the same refusal, whichever way it comes in.

Four doors: the file_read tool, a whole file attached in the app, ``@file:`` in a message, and a file sent on Telegram.
The first runs over ToolRPC; the next two through a booted hub, where a loopback model keeps what it is sent; the last
through the Telegram channel's own update handler.
"""
from __future__ import annotations

import re

import pytest

from agents.core.channels.pairing import SenderPairing
from agents.core.channels.telegram import TelegramChannel
from agents.core.file_tools import FileScope, FileTools, register_file_tools
from agents.core.office_export import create_docx, create_xlsx
from agents.core.tool_rpc import ToolRPCServer
from tests.fixtures.workspace import samples
from tests.support import document_samples as docs
from tests.test_h139_h522_composer_attachments import (  # noqa: F401 - the booted hub is a fixture
    ADMIN,
    ask,
    carried,
    hub,
    new_chat,
    told,
    upload,
    world,
)

COMMENT = (f'<w:comments xmlns:w="{samples.W_NS}"><w:comment w:id="3" w:author="A. Reader">'
           f'{samples.docx_paragraph("Is thirty days still right?")}</w:comment></w:comments>')


def contract() -> bytes:
    """A Word file with a table, a comment, text that was moved, and a picture."""
    moved = "<w:p><w:moveFrom><w:r><w:t>Moved words.</w:t></w:r></w:moveFrom></w:p>"
    picture = ('<w:p><w:r><w:drawing><a:blip xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"/>'
               "</w:drawing></w:r></w:p>")
    body = (samples.docx_paragraph("Contract for the roof") + moved + samples.docx_table([["Part", "Days"], ["Tiles", "30"]])
            + samples.docx_paragraph("Moved words.") + picture)
    kinds = samples._CONTENT_TYPES_DOCX.replace("</Types>", (
        '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.comments+xml"/></Types>'))
    return samples.build_docx(body, extra_parts={
        "[Content_Types].xml": kinds, "word/comments.xml": COMMENT, "word/_rels/document.xml.rels": (
            f'<Relationships xmlns="{samples.REL_NS}"><Relationship Id="rId5" Type="{samples.DOC_REL}/comments" '
            'Target="comments.xml"/></Relationships>')})


#: name: the file, words of it that every door gives, what every door says is missing
READ = {
    "report.pdf": (docs.pdf(docs.PROSE, docs.scan(), docs.scan(), docs.Page("Page four"), docs.scan("Received - page 5")),
                   ["The committee met on the third", "Page four"],
                   ["pages 2-3 of its 5 hold no text that can be read, such as a scan",
                    "pages 2-3 and 5 are mostly a picture, and what it shows is not in the text",
                    "what the pictures on pages 2-3 and 5 show is not in the text"]),
    "contract.docx": (contract(), ["Contract for the roof", "| Tiles | 30 |", "[comment 3] Is thirty days still right?"],
                      ["what its 1 picture shows is not in the text"]),
    "budget.xlsx": (samples.build_xlsx({"Costs": [["Part", "Paid on", "Share"], ["Roof | tiles", ("date", 46113), ("pct", 0.25)]]}),
                    ["## Sheet: Costs", "| Roof \\| tiles | 2026-04-01 | 25% |"], []),
    "plan.pptx": (docs.pptx(docs.slide("Plan of the year", "Repair the roof"), docs.slide(pictures=[0.9])),
                  ["## Slide 1: Plan of the year", "Repair the roof"],
                  ["slide 2 is mostly a picture, and what it shows is not in the text",
                   "what its 1 picture shows is not in the text"]),
    "study.ipynb": (docs.notebook({"cell_type": "markdown", "source": "# Load by hour"},
                                  docs.code("load.max()", {"output_type": "execute_result", "data": {"text/plain": "41.5"}}),
                                  docs.code("plot(load)", docs.shown(image_png="iVBORw0KGgo="))),
                    ["# Load by hour", "load.max()", "41.5"], ["what its 1 picture shows is not in the text"]),
    "letter.rtf": (b"{\\rtf1\\ansi\\ansicpg1250{\\header Page head}Dear all, the \\'baofer is late.\\par{\\pict 00}}",
                   ["the \u015fofer is late"],
                   ["not in the text: 1 header or footer", "what its 1 picture shows is not in the text"]),
    # the ending says less than the bytes
    "old-name.doc": (b"{\\rtf1 Minutes of the meeting}", ["Minutes of the meeting"], []),
    "new-inside.xls": (samples.build_xlsx({"Orders": [["Item"], ["Ladder"]]}), ["| Ladder |"], []),
    "page.xls": (b"<table><tr><td>Exported table</td></tr></table>\n", ["Exported table"], []),
}
OLD = "open it in the program that made it and save it as"
REFUSED = {
    "minutes.doc": (docs.old_office("WordDocument"),
                    f"this is a Word file of the old format, which Nerva does not read: {OLD} .docx"),
    "stock.xls": (docs.old_office("Workbook"),
                  f"this is an Excel file of the old format, which Nerva does not read: {OLD} .xlsx"),
    "show.ppt": (docs.old_office("PowerPoint Document"),
                 f"this is a PowerPoint file of the old format, which Nerva does not read: {OLD} .pptx"),
    "locked.docx": (docs.locked_office(), "this file is protected with a password"),
    "locked.xls": (docs.locked_office(), "save it as .xlsx without a password"),
    "locked.pdf": (samples.build_encrypted_pdf(), "protected with a password"),
    "show.pptm": (docs.pptx(docs.slide("A")), "this is a PowerPoint file with macros"),
    "deck.numbers": (docs.zipped({"Index/Document.iwa": b"\x00"}),
                     f"this is an Apple Numbers file, which Nerva does not read: {OLD} .xlsx"),
    "tool.xlsm": (docs.changed(samples.build_xlsx(), {"xl/vbaProject.bin": b"\x00"}), "this is an Excel file with macros"),
    "book.mobi": (b"Book\x00\x00BOOKMOBI", "this is a Kindle book"),
}


def tool(root):
    server = ToolRPCServer()
    register_file_tools(server, FileTools(FileScope([root])), enabled=True)

    async def read(name, **args):
        answer = await server.handle({"tool": "file_read", "args": {"path": name, **args}})
        assert answer["ok"], answer
        return answer["result"]

    return read


class Telegram:
    """The channel with a paired sender: what its turns and its replies were."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
        self.turns, self.said, self.fetched, self.data = [], [], 0, b""
        pairing = SenderPairing(tmp_path / "pairing.json")
        pairing.approve("telegram", "42")

        async def handler(text, **_more):
            self.turns.append(text)

        async def send(text, **_more):
            self.said.append(text)
            return True

        async def quiet(*_args, **_more):
            return None

        async def download(_file_id, _max_bytes):
            self.fetched += 1
            return self.data

        self.channel = TelegramChannel("offline", handler=handler, pairing=pairing)
        self.channel._bot_id, self.channel._bot_username = 99, "nerva_bot"
        self.channel.send, self.channel.send_action, self.channel._download_file = send, quiet, download

    async def file(self, name, data, caption=""):
        self.turns.clear()
        self.said.clear()
        self.data = data
        await self.channel._handle_update({"message": {
            "message_id": 1, "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "caption": caption,
            "document": {"file_id": "f", "file_size": len(data), "file_name": name}}})
        return "\n".join(self.turns), "\n".join(self.said)


@pytest.fixture
def telegram(tmp_path, monkeypatch):
    return Telegram(tmp_path, monkeypatch)


def say(hub, session, message):  # noqa: F811
    return hub.client.post("/chat", headers=ADMIN, json={"message": message, "session_id": session})


def plain(text: str) -> str:
    """Telegram's fence holds the text as one JSON line; a sentence there begins with a capital."""
    return re.sub(r'\\+(["|])', r"\1", text.replace("\\n", "\n")).lower()


@pytest.mark.parametrize("name", READ)
async def test_each_document_reads_the_same_through_the_tool_the_app_a_message_and_telegram(hub, telegram, name):  # noqa: F811
    data, words, missing = READ[name]
    (hub.mine / name).write_bytes(data)
    result = await tool(hub.mine)(name)
    assert result["ok"] is True, result
    chat = new_chat(hub, f"h444-{name.replace('.', '-')}")
    row = upload(hub, chat, name, data).json()
    assert row["notes"] == missing, row
    assert bool(missing) == bool(result.keys() & {"coverage_warning", "visual_content"})
    assert ask(hub, chat, [row["id"]]).status_code == 200
    attached = told(hub)
    hub.state.asked.clear()
    assert say(hub, chat, f"What does @file:{hub.mine / name} say?").status_code == 200
    named = told(hub)
    turn, said = await telegram.file(name, data, "What does it say?")
    for word in words:
        assert word in result["content"] and word in attached and word in named, word
        assert plain(word) in plain(turn), turn
    assert result["content"].strip() in attached and result["content"].strip() in named
    for note in missing:
        assert note in attached and note in named and plain(note) in plain(turn) and plain(note) in plain(said)
    assert bool(said) == bool(missing)


@pytest.mark.parametrize("name", REFUSED)
async def test_a_document_that_is_not_read_is_refused_in_the_same_words_everywhere(hub, telegram, name):  # noqa: F811
    data, words = REFUSED[name]
    (hub.mine / name).write_bytes(data)
    read = tool(hub.mine)
    result = await read(name)
    assert result["ok"] is False and words in result["detail"] and "content" not in result
    assert result["reason"] == ("extraction_failed" if name.endswith(".pdf") else "unsupported_document")
    assert (await read(name, line_limit=5))["reason"] == result["reason"]
    assert (await read(name, raw=True))["size"] == len(data)            # the way out that the refusal names
    chat = new_chat(hub, f"h444-no-{name.replace('.', '-')}")
    refused = upload(hub, chat, name, data)
    assert refused.status_code == 422 and words.lower() in refused.json()["detail"].lower(), refused.text
    assert carried(hub) == []
    assert say(hub, chat, f"What does @file:{hub.mine / name} say?").status_code == 200
    assert f"{name} — not attached: " in told(hub) and words in told(hub)
    turn, said = await telegram.file(name, data)
    assert turn == "" and words in said


async def test_a_long_document_says_where_it_was_cut_and_the_tool_reads_to_its_end(hub, telegram):  # noqa: F811
    data = docs.pdf(*[docs.Page(f"Chapter {n}. " + docs.PROSE * 9) for n in range(1, 61)])
    (hub.mine / "long.pdf").write_bytes(data)
    chat = new_chat(hub, "h444-long")
    row = upload(hub, chat, "long.pdf", data).json()
    assert row["sent_bytes"] == 64_000 < row["text_bytes"]
    [note] = row["notes"]
    last = int(re.fullmatch(r"a message carries its text up to page (\d+) of 60", note)[1])
    assert ask(hub, chat, [row["id"]]).status_code == 200
    assert f"Chapter {last}." in told(hub) and f"Chapter {last + 1}." not in told(hub) and note in told(hub)
    hub.state.asked.clear()
    assert say(hub, chat, f"Read @file:{hub.mine / 'long.pdf'}").status_code == 200
    assert "cut to 64000 bytes" in told(hub) and note in told(hub)
    turn, said = await telegram.file("long.pdf", data)
    assert re.search(r"only the first 8,000 of its [\d,]+ characters are here, up to page \d+ of 60", turn, re.IGNORECASE)
    assert "I am answering its beginning" in said and "of 60" in said and "Chapter 9." not in turn
    text, offset = "", 0
    read = tool(hub.mine)
    while offset is not None:
        page = await read("long.pdf", offset=offset, max_bytes=50_000)
        text, offset = text + page["content"], page.get("next_offset")
    assert [int(n) for n in re.findall(r"Chapter (\d+)\.", text)] == list(range(1, 61))


async def test_what_is_no_document_is_not_passed_off_as_text(tmp_path, telegram):
    """An archive is refused by name, a program's bytes are said to be no text, and a missing ending does not hide a
    document. Telegram fetches nothing that its name already rules out."""
    read = tool(tmp_path)
    for name, data in {"all.zip": docs.zipped({"a.txt": "x"}), "program.bin": b"MZ\x90\x00\x03",
                       "wide.txt": "preț".encode("utf-16"), "report": docs.pdf("Without an ending"),
                       "minutes": samples.build_docx(), "notes.md": b"%PDF- is how one begins",
                       "graph.dot": b"digraph { a -> b }"}.items():
        (tmp_path / name).write_bytes(data)
    archive = await read("all.zip")
    assert archive["reason"] == "unsupported_document" and "this is an archive" in archive["detail"]
    for name in ("program.bin", "wide.txt"):
        assert "not UTF-8 text" in (await read(name))["not_text"]
        assert "not UTF-8 text" in (await read(name, line_limit=1))["not_text"]
        assert "not_text" not in await read(name, raw=True)
    assert "Without an ending" in (await read("report"))["content"]
    assert (await read("minutes"))["format"] == "docx"
    assert (await read("notes.md"))["content"] == "%PDF- is how one begins"
    assert (await read("graph.dot"))["content"] == "digraph { a -> b }"
    for name in ("deck.key", "photo.jpg", "all.zip", "no ending"):
        turn, said = await telegram.file(name, b"anything")
        assert turn == "" and said and telegram.fetched == 0
    assert "Nerva reads PDF" in said


async def test_nothing_of_a_sheet_a_notebook_or_a_text_is_dropped_without_a_word(tmp_path):
    """The places where the readers used to stop, or skip, and say nothing."""
    read = tool(tmp_path)

    async def of(name, data):
        (tmp_path / name).write_bytes(data)
        return await read(name)

    lines = [{"output_type": "stream", "text": f"line {n}\n"} for n in range(80)]
    many = await of("many.ipynb", docs.notebook(*[docs.code(f"step({n})") for n in range(5200)], docs.code("", *lines)))
    assert "step(5199)" in many["content"] and "line 79" in many["content"] and "extraction_incomplete" not in many
    old = await of("old.ipynb", docs.old_notebook(
        {"cell_type": "heading", "level": 2, "source": "Results"},
        {"cell_type": "code", "input": "1+1", "outputs": [{"output_type": "pyout", "text": "2"}]}))
    assert "## Results" in old["content"] and "1+1" in old["content"] and "Output:\n2" in old["content"]
    table = await of("table.ipynb", docs.notebook(
        docs.code("t", docs.shown(text_html="<table><tr><td>7 pears</td></tr></table>")),
        docs.code("w", docs.shown(application_vnd="{}"))))
    assert "7 pears" in table["content"] and table["coverage_warning"]["outputs"] == 1

    sheet = docs.changed(samples.build_xlsx({"S": [["a"]], "Shapes": []}), {
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{samples.S_NS}"><sheetData><row r="1">'
                                    '<c r="A1"><v>0.30000000000000004</v></c><c r="B1"><f>A1*2</f></c>'
                                    '<c r="ALM1"><v>9</v></c></row></sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{samples.S_NS}"><sheetData/><drawing/></worksheet>',
        "xl/charts/chart1.xml": "<c/>", "xl/comments1.xml": "<comments><comment/><comment/></comments>"})
    out = await of("gaps.xlsx", sheet)
    assert "| 0.3 | =A1*2 | 9 |" in out["content"] and "this sheet holds a picture or a chart" in out["content"]
    assert (out["coverage_warning"]["formulas_without_result"], out["coverage_warning"]["comments"]) == (1, 2)
    assert "2 comments and 1 result of a formula" in out["coverage_warning"]["detail"]
    assert out["visual_content"]["charts"] == 1
    assert out["visual_content"]["mostly_image_ranges"] == [{"start_sheet": 2, "end_sheet": 2}]

    names = 'xmlns:office="urn:o" xmlns:table="urn:t" xmlns:text="urn:x" xmlns:draw="urn:d"'
    ods = await of("repeat.ods", docs.zipped({"content.xml": (
        f'<office:doc {names}><table:table table:name="R"><table:table-row table:number-rows-repeated="70">'
        "<table:table-cell><text:p>same</text:p></table:table-cell></table:table-row></table:table></office:doc>")}))
    assert ods["content"].count("| same |") == 64 and ods["coverage_warning"]["repeated_cells"] == 6
    odt = await of("index.odt", docs.zipped({
        "content.xml": f"<office:doc {names}><office:text><text:table-of-content><text:index-body><text:p>1 Start</text:p>"
                       "</text:index-body></text:table-of-content><text:tracked-changes><text:p>deleted</text:p>"
                       "</text:tracked-changes><draw:frame><draw:image/></draw:frame><text:p>Body</text:p></office:text></office:doc>",
        "styles.xml": f"<office:s {names}><office:master-styles><office:header><text:p>Head</text:p></office:header>"
                      "</office:master-styles></office:s>"}))
    assert odt["content"] == "1 Start\nBody" and odt["visual_content"]["images"] == 1
    assert odt["coverage_warning"]["headers_footers"] == 1


async def test_the_cells_of_a_workbook_say_what_they_hold_as_other_programs_write_them(tmp_path):
    """Formulas saved without a result (as openpyxl writes them), long numbers, and hours that go past a day."""
    read = tool(tmp_path)
    styles = (f'<styleSheet xmlns="{samples.S_NS}"><numFmts><numFmt numFmtId="164" formatCode="[h]:mm;@"/></numFmts><cellXfs>'
              '<xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="46"/><xf numFmtId="20"/></cellXfs></styleSheet>')
    cells = ('<c r="A1"><f>B1*2</f><v></v></c><c r="B1"><v>1234567890123456</v></c><c r="C1" s="1"><v>1.25</v></c>'
             '<c r="D1" s="2"><v>2.0001157407407407</v></c><c r="E1" s="3"><v>0.25</v></c><c r="F1" t="str"><f>""</f><v></v></c>'
             '<c r="G1"><v>7</v></c>')
    book = docs.changed(samples.build_xlsx({"S": [["a"]]}), {
        "xl/styles.xml": styles, "xl/drawings/drawing1.xml": "<d><sp><txBody/></sp></d>",
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{samples.S_NS}"><sheetData><row r="1">{cells}</row></sheetData></worksheet>'})
    (tmp_path / "hours.xlsx").write_bytes(book)
    out = await read("hours.xlsx")
    assert "| =B1*2 | 1234567890123456 | 30:00 | 48:00:10 | 06:00 |  | 7 |" in out["content"], out["content"]
    assert out["coverage_warning"]["detail"] == "Not in the content: 1 result of a formula and 1 text box."


async def test_a_damaged_part_beside_the_text_does_not_take_the_text_away(tmp_path):
    read = tool(tmp_path)
    broken = docs.changed(samples.build_xlsx({"S": [["kept"]]}), {"xl/styles.xml": "<broken", "xl/comments1.xml": "<broken"})
    deck = docs.changed(docs.pptx(docs.slide("Kept")), {"ppt/comments/comment1.xml": "<broken"})
    text = docs.zipped({"content.xml": '<d xmlns:text="urn:x"><text:text><text:p>kept</text:p></text:text></d>', "styles.xml": "<broken"})
    for name, data in (("a.xlsx", broken), ("a.pptx", deck), ("a.odt", text)):
        (tmp_path / name).write_bytes(data)
        out = await read(name)
        assert out["ok"] is True and "kept" in out["content"].lower()
        assert name == "a.odt" or out["coverage_warning"]["comments"] == 1


async def test_the_comments_of_an_opendocument_file_are_told_apart_from_its_text(tmp_path):
    read = tool(tmp_path)
    names = 'xmlns:office="urn:o" xmlns:table="urn:t" xmlns:text="urn:x" xmlns:dc="urn:c"'
    said = "<office:annotation><dc:creator>A. Reader</dc:creator><text:p>too long?</text:p></office:annotation>"
    (tmp_path / "a.odt").write_bytes(docs.zipped({
        "content.xml": f"<d {names}><office:text><text:p>Thirty{said} days</text:p></office:text></d>"}))
    assert (await read("a.odt"))["content"] == "Thirty [comment: too long?] days"
    (tmp_path / "a.ods").write_bytes(docs.zipped({"content.xml": (
        f'<d {names}><table:table table:name="S"><table:table-row><table:table-cell>{said}<text:p>30</text:p>'
        "</table:table-cell></table:table-row></table:table></d>")}))
    assert (await read("a.ods"))["coverage_warning"]["comments"] == 1


async def test_a_text_in_another_encoding_says_that_its_letters_are_wrong(hub):  # noqa: F811
    (hub.mine / "old.txt").write_bytes("Preț: 12 lei\n".encode("cp1250", "replace") + "caf\xe9\n".encode("latin-1"))
    (hub.mine / "marked.txt").write_text("a \ufffd that the file holds\n", encoding="utf-8")
    read = tool(hub.mine)
    for more in ({}, {"line_limit": 5}):
        assert "not UTF-8 text" in (await read("old.txt", **more))["not_text"]
        assert "not_text" not in await read("marked.txt", **more)
    assert say(hub, new_chat(hub, "h444-letters"), f"Read @file:{hub.mine / 'old.txt'}").status_code == 200
    assert "old.txt — not UTF-8 text" in told(hub)


async def test_files_that_nerva_makes_come_back_whole_and_without_a_warning(tmp_path):
    (tmp_path / "a.docx").write_bytes(create_docx("# Title\n\nA line."))
    (tmp_path / "a.xlsx").write_bytes(create_xlsx([["Name", "Total"], ["Roof", "12"]]))
    read = tool(tmp_path)
    for name in ("a.docx", "a.xlsx"):
        out = await read(name)
        assert out["ok"] and not out.keys() & {"coverage_warning", "visual_content", "extraction_incomplete"}
