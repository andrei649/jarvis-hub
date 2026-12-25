"""Finance workbooks an agent saves keep their formulas, calculate, and reconcile when read back.

Each model is synthetic, uses the formulas the matching documented workbook prescribes, is saved by
the real ``kanban_attach`` tool and read back through the hub's own preview of an Excel file. The
expected figures are worked out by hand.
"""
from __future__ import annotations

import base64
import json
import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.commands import Principal
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.runtime import register_kanban_tools
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.office_export import create_xlsx, create_xlsx_workbook, edit_office
from agents.core.tool_rpc import ToolRPCServer
from agents.core.workbook_formulas import (
    FormulaError,
    formula_text,
    named_areas,
    parse_formula,
    shifted,
)

S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
VECTORS = json.loads((Path(__file__).parent / "fixtures" / "workbook_formula_vectors.json").read_text(encoding="utf-8"))


def _tools(home) -> ToolRPCServer:
    server = ToolRPCServer()
    register_kanban_tools(server, home=lambda: home, enabled=lambda: True,
                          principal=lambda: Principal(channel="web", admin=True),
                          session_id=lambda: "s-owner", profiles=lambda: ("jarvis",))
    return server


async def _save(home, office: dict) -> tuple[dict, bytes]:
    """What the tool answers, and the stored attachment."""
    server = _tools(home)

    async def call(tool, args):
        answer = await server.handle({"tool": tool, "args": args}, actor="jarvis")
        return answer.get("result", answer)

    task = (await call("kanban_create", {"title": "model", "assignee": "jarvis"}))["task_id"]
    answer = await call("kanban_attach", {"task_id": task, "filename": "model.xlsx", "office": office})
    assert answer["ok"] is True, answer
    with kanban_scope(KanbanContext(home, "jarvis", can_mutate=True)), kb.connect_closing() as conn:
        stored = kb.list_attachments(conn, task)[0]
    return answer, Path(stored.stored_path).read_bytes()


def _cells(data: bytes) -> dict[str, dict[str, SimpleNamespace]]:
    """``{sheet: {address: formula, type, value}}`` as stored in the file."""
    out = {}
    with ZipFile(BytesIO(data)) as package:
        workbook = ET.fromstring(package.read("xl/workbook.xml"))
        for number, sheet in enumerate(workbook.iter(f"{S}sheet"), 1):
            root = ET.fromstring(package.read(f"xl/worksheets/sheet{number}.xml"))
            out[sheet.get("name")] = {cell.get("r"): SimpleNamespace(
                formula=cell.findtext(f"{S}f"), type=cell.get("t"),
                value=cell.findtext(f"{S}v") if cell.find(f"{S}v") is not None else cell.findtext(f"{S}is/{S}t"))
                for cell in root.iter(f"{S}c")}
    return out


def _preview(data: bytes) -> dict[str, dict[str, list[str]]]:
    """``{sheet: {row label: other cells}}`` as the hub shows the file to the owner."""
    response = TestClient(web.app).post("/api/canvas/office-preview", params={"kind": "xlsx"}, content=data,
                                        headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 200, response.text
    sheets = {}
    for segment in response.json()["segments"]:
        rows = [[cell.strip() for cell in line.strip().strip("|").split("|")]
                for line in segment["text"].splitlines() if line.startswith("|") and "---" not in line]
        sheets[segment["label"]] = {row[0]: row[1:] for row in rows}
    return sheets


def _numbers(cells: list[str]) -> list[float]:
    return [float(cell) for cell in cells if cell]


def _near(value):
    return pytest.approx(value, rel=1e-9)


THREE_STATEMENTS = {"format": "xlsx", "allow_safe_formulas": True, "sheets": [
    {"name": "Income", "rows": [
        ["Income statement", "Drivers", "Year 1", "Year 2"],
        ["Revenue", "0.1", "1000", "=C2*(1+$B$2)"],
        ["Cost of revenue", "0.6", "=C2*$B$3", "=D2*$B$3"],
        ["Gross profit", "", "=C2-C3", "=D2-D3"],
        ["Depreciation", "", "50", "60"],
        ["EBIT", "", "=C4-C5", "=D4-D5"],
        ["Interest", "0.05", "='Balance sheet'!B7*$B$7", "='Balance sheet'!C7*$B$7"],
        ["Pre-tax income", "", "=C6-C7", "=D6-D7"],
        ["Tax", "0.2", "=MAX(0,C8*$B$9)", "=MAX(0,D8*$B$9)"],
        ["Net income", "", "=C8-C9", "=D8-D9"]]},
    {"name": "Balance sheet", "rows": [
        ["Balance sheet", "Opening", "Year 1", "Year 2"],
        ["Cash", "100", "='Cash flow'!C9", "='Cash flow'!D9"],
        ["Receivables", "80", "=Income!C2*0.1", "=Income!D2*0.1"],
        ["Fixed assets", "500", "=B4+'Cash flow'!$B$5-Income!C5", "=C4+'Cash flow'!$B$5-Income!D5"],
        ["Total assets", "=SUM(B2:B4)", "=SUM(C2:C4)", "=SUM(D2:D4)"],
        ["Payables", "60", "=Income!C3*0.1", "=Income!D3*0.1"],
        ["Debt", "300", "=B7-'Cash flow'!$B$6", "=C7-'Cash flow'!$B$6"],
        ["Total liabilities", "=B6+B7", "=C6+C7", "=D6+D7"],
        ["Equity", "=B5-B8", "=B9+Income!C10-'Cash flow'!C7", "=C9+Income!D10-'Cash flow'!D7"],
        ["Check", "=B5-B8-B9", "=C5-C8-C9", "=D5-D8-D9"]]},
    {"name": "Cash flow", "rows": [
        ["Cash flow", "Drivers", "Year 1", "Year 2"],
        ["Net income and depreciation", "", "=Income!C10+Income!C5", "=Income!D10+Income!D5"],
        ["Change in receivables", "", "='Balance sheet'!B3-'Balance sheet'!C3", "='Balance sheet'!C3-'Balance sheet'!D3"],
        ["Change in payables", "", "='Balance sheet'!C6-'Balance sheet'!B6", "='Balance sheet'!D6-'Balance sheet'!C6"],
        ["Capital expenditure", "70", "=-$B$5", "=-$B$5"],
        ["Debt repayment", "40", "=-$B$6", "=-$B$6"],
        ["Dividends", "0.25", "=Income!C10*$B$7", "=Income!D10*$B$7"],
        ["Opening cash", "", "='Balance sheet'!B2", "=C9"],
        ["Closing cash", "", "=C8+SUM(C2:C6)-C7", "=D8+SUM(D2:D6)-D7"],
        ["Cash tie-out", "", "='Balance sheet'!C2-C9", "='Balance sheet'!D2-D9"]]},
]}


@pytest.mark.asyncio
async def test_three_statement_workbook_reconciles_across_its_sheets_and_after_a_driver_changes(tmp_path):
    answer, data = await _save(tmp_path, THREE_STATEMENTS)
    assert "formulas_kept_as_text" not in answer
    stored = _cells(data)
    assert stored["Balance sheet"]["C2"].formula == "'Cash flow'!C9"
    assert stored["Balance sheet"]["C10"].formula == "C5-C8-C9"

    def reconcile(shown):
        balance, cash, income = shown["Balance sheet"], shown["Cash flow"], shown["Income"]
        assert balance["Check"] == ["0", "0", "0"]
        assets, liabilities, equity = (_numbers(balance[row]) for row in ("Total assets", "Total liabilities", "Equity"))
        assert [a - b - c for a, b, c in zip(assets, liabilities, equity, strict=True)] == pytest.approx([0, 0, 0], abs=1e-9)
        assert _numbers(cash["Closing cash"]) == _numbers(balance["Cash"])[1:]
        assert _numbers(cash["Cash tie-out"]) == [0, 0]
        return _numbers(income["Net income"]), _numbers(cash["Closing cash"])

    # Year 1: 1000 - 600 - 50 - 300*5% = 335, less 20% tax = 268. Cash: 100 + 268 + 50 - 20 + 0 - 70 - 40 - 67 = 221.
    # Year 2: 1100 - 660 - 60 - 260*5% = 367, less tax = 293.6. Cash: 221 + 293.6 + 60 - 10 + 6 - 70 - 40 - 73.4 = 387.2.
    net_income, closing = reconcile(_preview(data))
    assert (net_income, closing) == (_near([268, 293.6]), _near([221, 387.2]))

    edited = TestClient(web.app).post("/api/canvas/office-edit", json={
        "kind": "xlsx", "source_base64": base64.b64encode(data).decode("ascii"),
        "sheet": "Income", "target": "C2", "replacement": "2000"})
    assert edited.status_code == 200
    # Revenue 2000: 2000 - 1200 - 50 - 15 = 735, less tax = 588.
    # Cash: 100 + 588 + 50 - 120 + 60 - 70 - 40 - 147 = 421.
    net_income, closing = reconcile(_preview(edited.content))
    assert (net_income[0], closing[0]) == (_near(588), _near(421))


@pytest.mark.asyncio
async def test_dcf_workbook_discounts_each_year_and_the_terminal_value(tmp_path):
    answer, data = await _save(tmp_path, {"format": "xlsx", "allow_safe_formulas": True, "sheets": [
        {"name": "Assumptions", "rows": [["Input", "Value"], ["WACC", "0.1"], ["Terminal growth", "0.02"],
                                         ["Net debt", "150"], ["Shares", "50"]]},
        {"name": "DCF", "rows": [
            ["Year", "1", "2", "3"],
            ["Free cash flow", "110", "121", "133.1"],
            ["Discount factor", *(f"=1/(1+Assumptions!$B$2)^{column}1" for column in "BCD")],
            ["Mid-year factor", *(f"=1/(1+Assumptions!$B$2)^({column}1-0.5)" for column in "BCD")],
            ["Present value", *(f"={column}2*{column}3" for column in "BCD")],
            ["Terminal value", "", "", "=D2*(1+Assumptions!B3)/(Assumptions!B2-Assumptions!B3)"],
            ["PV of terminal value", "", "", "=D6*D3"],
            ["Enterprise value", "", "", "=SUM(B5:D5)+D7"],
            ["Equity value per share", "", "", "=(D8-Assumptions!B4)/Assumptions!B5"]]}]})
    assert "formulas_kept_as_text" not in answer
    stored = _cells(data)["DCF"]
    assert stored["D3"].formula == "1/(1+'Assumptions'!$B$2)^D1"
    assert stored["D6"].formula == "D2*(1+'Assumptions'!B3)/('Assumptions'!B2-'Assumptions'!B3)"
    shown = _preview(data)["DCF"]
    assert _numbers(shown["Discount factor"]) == _near([0.909090909090909, 0.826446280991736, 0.751314800901578])
    assert _numbers(shown["Mid-year factor"])[0] == pytest.approx(0.9535, abs=5e-5)  # the documented example
    assert _numbers(shown["Present value"]) == _near([100, 100, 100])
    # 133.1 * 1.02 / 0.08 = 1697.025; / 1.331 = 1275; + 300 = 1575; (1575 - 150) / 50 = 28.5
    assert _numbers(shown["Terminal value"]) == _near([1697.025])
    assert _numbers(shown["PV of terminal value"]) == _near([1275])
    assert _numbers(shown["Enterprise value"]) == _near([1575])
    assert _numbers(shown["Equity value per share"]) == _near([28.5])


@pytest.mark.asyncio
async def test_lbo_workbook_carries_debt_forward_and_returns_the_multiple_and_annual_rate(tmp_path):
    answer, data = await _save(tmp_path, {"format": "xlsx", "allow_safe_formulas": True, "sheets": [
        {"name": "Debt", "rows": [
            ["Year", "1", "2", "3"],
            ["Opening debt", "600", "=B5", "=C5"],
            ["Cash for debt", "250", "250", "250"],
            ["Repayment", *(f"=-MIN({column}2,{column}3)" for column in "BCD")],
            ["Closing debt", *(f"={column}2+{column}4" for column in "BCD")],
            ["Interest", *(f"={column}2*0.08" for column in "BCD")]]},
        {"name": "Returns", "rows": [
            ["Item", "Entry", "Year 1", "Year 2", "Exit"],
            ["Exit EBITDA", "", "", "", "216"],
            ["Exit multiple", "", "", "", "8"],
            ["Exit equity", "", "", "", "=E2*E3-Debt!D5"],
            ["Equity flows", "-1000", "0", "0", "=E4"],
            ["Money multiple", "", "", "", "=E5/-B5"],
            ["Annual return", "", "", "", "=E6^(1/3)-1"],
            ["IRR", "", "", "", "=IRR(B5:E5)"]]}]})
    assert "formulas_kept_as_text" not in answer
    stored = _cells(data)
    assert stored["Debt"]["C2"].formula == "B5"
    assert stored["Returns"]["E4"].formula == "E2*E3-'Debt'!D5"
    shown = _preview(data)
    opening, repaid, closing = (_numbers(shown["Debt"][row]) for row in ("Opening debt", "Repayment", "Closing debt"))
    assert (opening, repaid, closing) == ([600, 350, 100], [-250, -250, -100], [350, 100, 0])
    assert closing == [start + paid for start, paid in zip(opening, repaid, strict=True)] and opening[1:] == closing[:-1]
    assert _numbers(shown["Debt"]["Interest"]) == _near([48, 28, 8])
    # 216 * 8 = 1728 for 1000 over three years: 1.728 = 1.2 cubed.
    returns = shown["Returns"]
    assert [_numbers(returns[row])[-1] for row in ("Exit equity", "Money multiple", "Annual return", "IRR")] == _near(
        [1728, 1.728, 0.2, 0.2])


@pytest.mark.asyncio
async def test_merger_workbook_shows_accretion_and_dilution_against_the_buyers_own_earnings(tmp_path):
    def summary(column):
        return [f"=(Deal!B2+Deal!B3+Deal!{column}4*(1-Deal!B5))/(Deal!B6+Deal!{column}7)", "=Deal!$B$2/Deal!$B$6"]

    accretive, dilutive = summary("B"), summary("C")
    answer, data = await _save(tmp_path, {"format": "xlsx", "allow_safe_formulas": True, "sheets": [
        {"name": "Deal", "rows": [
            ["Input", "Few shares", "Many shares"],
            ["Buyer net income", "400", "400"], ["Target net income", "100", "100"],
            ["Synergies before tax", "50", "0"], ["Tax rate", "0.2", "0.2"],
            ["Buyer shares", "200", "200"], ["New shares issued", "25", "75"]]},
        {"name": "Accretion", "rows": [
            ["Result", "Few shares", "Many shares"],
            ["Combined EPS", accretive[0], dilutive[0]],
            ["Standalone EPS", accretive[1], dilutive[1]],
            ["Accretion / (dilution)", "=B2-B3", "=C2-C3"],
            ["Accretion / (dilution) %", "=B2/B3-1", "=C2/C3-1"],
            ["Breakeven synergies", "=(B3*(Deal!B6+Deal!B7)-Deal!B2-Deal!B3)/(1-Deal!B5)",
             "=(C3*(Deal!C6+Deal!C7)-Deal!C2-Deal!C3)/(1-Deal!C5)"]]}]})
    assert "formulas_kept_as_text" not in answer
    assert _cells(data)["Accretion"]["B5"].formula == "B2/B3-1"
    shown = _preview(data)["Accretion"]
    # (400 + 100 + 50*0.8) / 225 = 2.4 against 400 / 200 = 2, so +20%; 500 / 275 = 1.8181..., so -9.0909...%.
    assert _numbers(shown["Combined EPS"]) == _near([2.4, 500 / 275])
    assert _numbers(shown["Standalone EPS"]) == [2, 2]
    assert _numbers(shown["Accretion / (dilution)"]) == _near([0.4, 500 / 275 - 2])
    assert _numbers(shown["Accretion / (dilution) %"]) == _near([0.2, -1 / 11])
    # 2 * 275 - 500 = 50 after tax needs 62.5 before tax; with few shares the deal already clears by 50 / 0.8.
    assert _numbers(shown["Breakeven synergies"]) == _near([-62.5, 62.5])


@pytest.mark.asyncio
async def test_comps_workbook_calculates_the_multiples_their_statistics_and_the_ranking(tmp_path):
    companies = [("North", "900", "300", "60"), ("South", "1200", "300", "100"),
                 ("East", "500", "250", "25"), ("West", "800", "400", "50")]
    rows = [["Company", "Enterprise value", "Revenue", "EBITDA", "EV/Revenue", "EV/EBITDA", "Margin", "Rank"]]
    rows += [[*company, f"=B{at}/C{at}", f"=B{at}/D{at}", f"=D{at}/C{at}", f"=RANK(F{at},F$2:F$5)"]
             for at, company in enumerate(companies, 2)]
    statistics = {"Maximum": "MAX({0}2:{0}5)", "75th percentile": "QUARTILE({0}2:{0}5,3)", "Median": "MEDIAN({0}2:{0}5)",
                  "25th percentile": "QUARTILE({0}2:{0}5,1)", "Minimum": "MIN({0}2:{0}5)",
                  "Mean": "AVERAGE({0}2:{0}5)", "Second": "LARGE({0}2:{0}5,2)"}
    rows += [[label, "", "", "", *("=" + text.format(column) for column in "EFG"), ""] for label, text in statistics.items()]
    answer, data = await _save(tmp_path, {"format": "xlsx", "allow_safe_formulas": True, "rows": rows})
    assert "formulas_kept_as_text" not in answer
    stored = _cells(data)["Sheet1"]
    assert (stored["E2"].formula, stored["H4"].formula) == ("B2/C2", "RANK(F4,F$2:F$5)")
    shown = _preview(data)["Sheet1"]
    assert [_numbers(shown[name[0]])[3:] for name in companies] == [
        _near([3, 15, 0.2, 3]), _near([4, 12, 1 / 3, 4]), _near([2, 20, 0.1, 1]), _near([2, 16, 0.125, 2])]
    ranked = sorted((name[0] for name in companies), key=lambda name: _numbers(shown[name])[-1])
    assert ranked == ["East", "West", "North", "South"]  # by EV/EBITDA, highest first
    # EV/EBITDA in order: 12, 15, 16, 20.
    assert {label: _numbers(shown[label])[1] for label in statistics} == {
        "Maximum": 20, "75th percentile": 17, "Median": 15.5, "25th percentile": 14.25, "Minimum": 12,
        "Mean": 15.75, "Second": 16}


def test_shared_formulas_are_written_as_the_grammar_says_and_give_the_expected_values():
    titles = VECTORS["sheets"]
    accepted = [text for text, _written in VECTORS["accepted"]]
    kept: list[str] = []
    data = create_xlsx_workbook([("Formulas", [[text] for text in accepted]), *((title, [["x"]]) for title in titles)],
                                allow_safe_formulas=True, kept_as_text=kept)
    cells = _cells(data)["Formulas"]
    assert not kept
    assert [cells[f"A{at}"].formula for at in range(1, len(accepted) + 1)] == [w for _text, w in VECTORS["accepted"]]

    table = [*VECTORS["table"], *[[""] * 4] * (len(VECTORS["values"]) + 1 - len(VECTORS["table"]))]
    rows = [[*row, formula] for row, formula in zip(table, ["Check", *(f for f, _v in VECTORS["values"])], strict=True)]
    cells = _cells(create_xlsx(rows, allow_safe_formulas=True))["Sheet1"]
    for at, (formula, expected) in enumerate(VECTORS["values"], 2):
        cell = cells[f"E{at}"]
        if isinstance(expected, str):
            assert (cell.type, cell.value) == ("e" if expected.startswith("#") else "str", expected), formula
        else:
            assert float(cell.value) == pytest.approx(expected, rel=1e-9, abs=1e-12), formula


@pytest.mark.asyncio
async def test_a_formula_outside_the_grammar_stays_text_through_every_entrance(tmp_path):
    client = TestClient(web.app)
    refused = VECTORS["refused"]
    office = {"format": "xlsx", "allow_safe_formulas": True}
    answer, saved = await _save(tmp_path, {**office, "sheets": [
        {"name": "Refused", "rows": [[text] for text in refused]},
        *({"name": title, "rows": [["1"]]} for title in ("Income", "FY2026", "cmd|calc", "Book.xlsx"))]})
    exported = client.post("/api/canvas/export", json={
        "format": "xlsx", "rows": [[text] for text in refused], "formulas": True}).content
    for data in (saved, exported):
        cells = next(iter(_cells(data).values()))
        assert [(cell.type, cell.formula) for cell in cells.values()] == [("inlineStr", None)] * len(refused)
        assert [cell.value.replace("_x005F_", "_") for cell in cells.values()] == [text.replace("\r", "") for text in refused]
        with ZipFile(BytesIO(data)) as package:
            assert not [name for name in package.namelist() if "external" in name.lower()]
            assert all(b"External" not in package.read(name) for name in package.namelist() if name.endswith(".rels"))
    assert answer["formulas_kept_as_text_total"] == sum(text.startswith("=") for text in refused)
    assert answer["formulas_kept_as_text"][0] == "Refused!A5"
    for text in refused:
        with pytest.raises(ValueError, match="safe formula grammar"):
            edit_office(saved, "xlsx", "A1", text, "Income", True)
    # A sheet the workbook does not have is a broken link; a one-table download has no other sheet.
    answer, _data = await _save(tmp_path, {**office, "sheets": [{"name": "Income", "rows": [["=Costs!A1", "=income!B2"]]}]})
    assert answer["formulas_kept_as_text"] == ["Income!A1"]
    exported = client.post("/api/canvas/export", json={"format": "xlsx", "rows": [["=Sheet1!B1", "2"]], "formulas": True})
    assert _cells(exported.content)["Sheet1"]["A1"].formula is None


def test_the_excel_download_keeps_formulas_only_when_asked():
    client = TestClient(web.app)
    body = {"format": "xlsx", "rows": [["Price", "Units", "Total"], ["2.5", "4", "=A2*B2"]]}
    plain = _cells(client.post("/api/canvas/export", json=body).content)["Sheet1"]["C2"]
    assert (plain.formula, plain.type, plain.value) == (None, "inlineStr", "=A2*B2")
    kept = client.post("/api/canvas/export", json={**body, "formulas": True}).content
    total = _cells(kept)["Sheet1"]["C2"]
    assert (total.formula, total.type, total.value) == ("A2*B2", None, "10")
    with ZipFile(BytesIO(kept)) as package:  # the app that opens it works the result out again
        assert b'<calcPr fullCalcOnLoad="1"/>' in package.read("xl/workbook.xml")


@pytest.mark.asyncio
async def test_amounts_written_with_two_decimals_are_numbers_the_formulas_add_up(tmp_path):
    rows = [["Item", "Amount"], ["Rent", "1200.50"], ["Refund", "-200.00"], ["Rate", "0.10"], ["Noise", "0.30000000000000004"],
            ["Code", "007.50"], ["Account", "1234567890123456"], ["Total", "=SUM(B2:B7)"], ["Discount", "=1/(1+B4)"]]
    _answer, data = await _save(tmp_path, {"format": "xlsx", "allow_safe_formulas": True, "rows": rows})
    cells = _cells(data)["Sheet1"]
    assert [cells[f"B{at}"].value for at in range(2, 6)] == ["1200.5", "-200", "0.1", "0.30000000000000004"]
    assert [(cells[at].type, cells[at].value) for at in ("B6", "B7")] == [("inlineStr", "007.50"), ("inlineStr", "1234567890123456")]
    assert float(cells["B8"].value) == _near(1000.9)
    assert float(cells["B9"].value) == _near(1 / 1.1)
    # A number the owner edits stays a number, and a text cell stays text.
    cells = _cells(edit_office(data, "xlsx", "B2", "2200.50"))["Sheet1"]
    assert (cells["B2"].type, cells["B2"].value, float(cells["B8"].value)) == (None, "2200.5", _near(2000.9))
    assert _cells(edit_office(data, "xlsx", "B6", "12.50"))["Sheet1"]["B6"].type == "inlineStr"
    # The plain download still writes such a cell as it reads.
    assert _cells(create_xlsx(rows))["Sheet1"]["B2"].value == "1200.50"


def test_a_result_that_rested_on_a_number_replaced_by_text_is_not_shown_as_current():
    data = create_xlsx([["0.1", "=1/(1+A1)", "=B1*2", "=D2+1"], ["1", "2", "3", "4"]], allow_safe_formulas=True)
    cells = _cells(edit_office(data, "xlsx", "A1", "20%"))["Sheet1"]
    assert [(cells[at].formula, cells[at].value) for at in ("B1", "C1", "D1")] == [
        ("1/(1+A1)", None), ("B1*2", None), ("D2+1", "5")]


def _with_sheet(data: bytes, *changes: tuple[str, str]) -> bytes:
    """*data* as another program may have stored it: each text in the first sheet's XML replaced."""
    packed = BytesIO()
    with ZipFile(BytesIO(data)) as package, ZipFile(packed, "w") as out:
        for name in package.namelist():
            content = package.read(name).decode("utf-8")
            if name == "xl/worksheets/sheet1.xml":
                for old, new in changes:
                    assert old in content
                    content = content.replace(old, new)
            out.writestr(name, content)
    return packed.getvalue()


def test_an_edit_leaves_no_old_result_that_rests_on_the_edited_cell():
    # F1 is a TRUE switch, which Nerva does not read as a number: B1, C1 and D1 are the spreadsheet app's own results.
    data = _with_sheet(
        create_xlsx([["100", "=A1*F1", "=B1+1", "=F1+1", "=A1+1", "1"]], allow_safe_formulas=True),
        ('<c r="F1"><v>1</v></c>', '<c r="F1" t="b"><v>1</v></c>'))
    cells = _cells(edit_office(data, "xlsx", "A1", "200"))["Sheet1"]
    assert [cells[at].value for at in ("B1", "C1", "D1", "E1")] == [None, None, "2", "201"]
    # A model with a circular reference, as Excel stores it with iterative calculation on.
    data = _with_sheet(create_xlsx([["100", "=A1-C1", "=B1*0.25", "7"]], allow_safe_formulas=True),
                       ("<f>A1-C1</f>", "<f>A1-C1</f><v>80</v>"), ("<f>B1*0.25</f>", "<f>B1*0.25</f><v>20</v>"))
    assert [_cells(edit_office(data, "xlsx", "A1", "200"))["Sheet1"][at].value for at in ("B1", "C1")] == [None, None]
    assert [_cells(edit_office(data, "xlsx", "D1", "8"))["Sheet1"][at].value for at in ("B1", "C1")] == ["80", "20"]
    # More cells to read than Nerva does at once: 1500 running totals the app had worked out.
    rows = "".join(f'<row r="{at}"><c r="A{at}"><v>1</v></c><c r="B{at}"><f>SUM(A$1:A{at})</f><v>{at}</v></c></row>'
                   for at in range(1, 1501))
    data = _with_sheet(create_xlsx([["1"]], allow_safe_formulas=True), ('<row r="1"><c r="A1"><v>1</v></c></row>', rows))
    cells = _cells(edit_office(data, "xlsx", "A1", "5"))["Sheet1"]
    assert cells["B2"].value == "6"
    assert all(cells[f"B{at}"].value in (None, str(at + 4)) for at in range(1, 1501))


def test_a_circular_or_very_long_calculation_is_left_to_the_spreadsheet_app():
    cells = _cells(create_xlsx([["=B1+1", "=A1+1", "=A1"], ["1", "2", "=SUM(A2:B2)"]], allow_safe_formulas=True))["Sheet1"]
    assert [(cells[at].formula, cells[at].value) for at in ("A1", "B1", "C1")] == [("B1+1", None), ("A1+1", None), ("A1", None)]
    assert cells["C2"].value == "3"
    chain = _cells(create_xlsx([["1"], *([f"=A{row}+1"] for row in range(1, 1001))], allow_safe_formulas=True))["Sheet1"]
    assert chain["A1001"].value == "1001"
    heavy = _cells(create_xlsx([["=SUM(A2:BL1001)"] * 64, *[["1"] * 64] * 1000], allow_safe_formulas=True))["Sheet1"]
    assert (heavy["A1"].value, heavy["BL1"].value, heavy["BL1"].formula) == ("64000", None, "SUM(A2:BL1001)")


def _stored(data: bytes, *sheets: str) -> bytes:
    """*data* with these cells as the rows of its sheets, in order, as another program may have written them."""
    packed = BytesIO()
    with ZipFile(BytesIO(data)) as package, ZipFile(packed, "w") as out:
        for name in package.namelist():
            content = package.read(name).decode("utf-8")
            for at, cells in enumerate(sheets, 1):
                if name == f"xl/worksheets/sheet{at}.xml":
                    content = re.sub(r"<sheetData>.*</sheetData>", lambda _m, cells=cells: f"<sheetData>{cells}</sheetData>", content, flags=re.S)
            out.writestr(name, content)
    return packed.getvalue()


def test_an_edit_takes_out_only_the_results_that_may_rest_on_it():
    """Formulas Nerva cannot work out, on both sheets: those that read the edited cell lose their result, and what
    rests on them does; every other result is there, and those that can be worked out are up to date."""
    book = create_xlsx_workbook([("Prices", [["1"]]), ("Orders", [["1"]])], freeze_header=False, bold_header=False, allow_safe_formulas=True)
    row = '<row r="{0}">{1}</row>'.format
    prices = (row(1, '<c r="A1"><v>2</v></c><c r="B1"><f>IF(A1&gt;1,"many",0)</f><v>7</v></c><c r="C1"><f>B1+1</f><v>8</v></c>'
                     '<c r="D1"><f>A1*3</f><v>6</v></c><c r="E1"><f>IF(F1="A1",1,0)</f><v>1</v></c><c r="F1"><v>5</v></c>'
                     '<c r="G1"><f>E1*F1</f><v>5</v></c><c r="H1"><f>Rate*2</f><v>9</v></c><c r="I1"><f>H1+F1</f><v>14</v></c>'))
    filled = "".join(row(at, f'<c r="A{at}"><v>{at}</v></c><c r="B{at}">' + (
        '<f t="shared" ref="B1:B3" si="0">A1*Prices!$A$1</f>' if at == 1 else '<f t="shared" si="0"/>') + f'<v>{at * 2}</v></c><c r="C{at}">' + (
        '<f t="shared" ref="C1:C3" si="1">IF(A1=2,Prices!A1,0)</f>' if at == 1 else '<f t="shared" si="1"/>') + '<v>0</v></c>')
        for at in (1, 2, 3))
    spread = row(5, '<c r="A5"><f t="array" ref="A5:B5">TRANSPOSE(Prices!A1:A2)</f><v>2</v></c><c r="B5"><v>0</v></c>'
                    '<c r="C5"><f t="array" ref="C5:D5">TRANSPOSE(A1:A2)</f><v>1</v></c><c r="D5"><v>2</v></c><c r="E5"><f>D5+1</f><v>3</v></c>')
    cells = _cells(edit_office(_stored(book, prices, filled + spread), "xlsx", "A1", "5", "Prices"))
    first, second = cells["Prices"], cells["Orders"]
    assert [first[f"{column}1"].value for column in "ABCDEFGHI"] == ["5", None, None, "15", "1", "5", "5", None, None]
    assert [second[f"B{at}"].value for at in (1, 2, 3)] == ["5", "10", "15"]
    # C1 names A1 of the other sheet; the two below it were filled down, and read A2 and A3.
    assert [second[f"C{at}"].value for at in (1, 2, 3)] == [None, "0", "0"]
    assert [second[at].value for at in ("A5", "B5", "C5", "D5", "E5")] == [None, None, "1", "2", "3"]


@pytest.mark.parametrize(("text", "read"), [
    ('IF(A1>0,"B2",C3:D4)', [("Here", (1, 1), (1, 1)), ("Here", (3, 3), (4, 4))]),
    ("SUMIF('My ''own'' sheet'!$B:$C,1E5,2:3)", [("My 'own' sheet", (2, 1), (3, 1_048_576)), ("Here", (1, 2), (16_384, 3))]),
    ("_xlfn.XLOOKUP(TRUE, other!A1 : B2, 1.5)", [("Other", (1, 1), (2, 2))]), ("NOW()", []), ("LOG10(A10)", [("Here", (1, 10), (1, 10))]),
    ("Rate*2", None), ("INDIRECT(A1)", None), ("A1:INDEX(B1:B9,2)", None), ("INDEX(B1:B9,2):A9", None), ("Table1[Price]", None),
    ("[1]Sheet1!A1", None), ("Other!Rate+A1", None), ("Other!#REF!+A1", None), ("Gone!A1", None), ("Here:Other!A1", None), ("'Here:Other'!A1", None),
    ("'", None), ("A1" + " " * 9000, None), ("A1048577", None), ("_xlfn.ANCHORARRAY(A1)", None), ("Other!", None),
])
def test_what_a_formula_outside_the_grammar_reads_is_told_by_its_text_or_not_at_all(text, read):
    sheets = {"here": "Here", "other": "Other", "my 'own' sheet": "My 'own' sheet"}
    assert named_areas(text, "Here", sheets) == read


def test_a_formula_that_was_filled_down_reads_what_its_place_says():
    parsed = parse_formula("=SUM($A1:B$2)-C3*Other!Z9")
    assert formula_text(shifted(parsed, 1, 2)) == "SUM($A3:C$2)-D5*'Other'!AA11"
    with pytest.raises(FormulaError):
        shifted(parsed, 0, 1_048_570)
    assert named_areas("IF($A1,B$2,C:$D)+SUM(3:$4)", "Here", {}, 1, 2) == [
        ("Here", (1, 3), (1, 3)), ("Here", (3, 2), (3, 2)), ("Here", (4, 1), (4, 1_048_576)), ("Here", (1, 5), (16_384, 4))]
    assert named_areas("IF(A1,1)", "Here", {}, -1, 0) is None


@pytest.mark.parametrize(("other", "refreshed"), [
    (b'<c r="C1"><f>VLOOKUP(D7,D1:E9,2)</f><v>4</v></c>', "15"),  # a formula Nerva does not know, on other cells
    (b'<c r="C1"><f>D1+1</f><v>4</v></c><c r="D1" t="b"><v>1</v></c>', "15"),  # a cell Nerva does not read as a number
])
def test_an_edit_keeps_results_nerva_cannot_work_out_and_asks_the_app_to_recalculate(other, refreshed):
    with ZipFile(BytesIO(create_xlsx([["2", "=A1*3", "4"]], allow_safe_formulas=True))) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    for name, old, new in (("xl/worksheets/sheet1.xml", b'<c r="C1"><v>4</v></c>', other),
                           ("xl/workbook.xml", b'<calcPr fullCalcOnLoad="1"/>', b'<calcPr calcId="191029"/>')):
        assert old in parts[name]
        parts[name] = parts[name].replace(old, new)
    packed = BytesIO()
    with ZipFile(packed, "w") as package:
        for name, content in parts.items():
            package.writestr(name, content)
    edited = edit_office(packed.getvalue(), "xlsx", "A1", "5", "Sheet1")
    cells = _cells(edited)["Sheet1"]
    assert (cells["A1"].value, cells["B1"].value, cells["C1"].value) == ("5", refreshed, "4")
    with ZipFile(BytesIO(edited)) as package:
        assert b'<calcPr calcId="191029" fullCalcOnLoad="1"/>' in package.read("xl/workbook.xml")


def test_the_attach_tool_offers_sheets_and_formulas_to_the_model(tmp_path):
    schema = next(tool for tool in _tools(tmp_path).tools() if tool["name"] == "kanban_attach")
    text = json.dumps(schema)
    assert "allow_safe_formulas" in text and '"sheets"' in text
