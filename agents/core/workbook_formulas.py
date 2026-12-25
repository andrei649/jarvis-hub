"""The spreadsheet formulas Nerva writes into a workbook, and their results.

A formula is parsed by an allowlist and written back from the parsed form, so nothing that is
not listed here can reach a formula cell: no strings, names, external links, DDE items or other
functions. ``frontend/src/workshop-studio/formula.ts`` is the interface's copy of this grammar;
``tests/fixtures/workbook_formula_vectors.json`` is checked on both sides, so change them together.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

MAX_FORMULA_CHARS = 1024
MAX_FORMULA_DEPTH = 32
MAX_COLUMN, MAX_ROW = 16_384, 1_048_576
_MAX_CELL_READS = 1_000_000

# Fewest and most arguments. The names in _RANGE_AT take a cell range at that position, the
# names in _LISTS take ranges and values alike.
_FUNCTIONS = {
    "SUM": (1, 255), "AVERAGE": (1, 255), "MIN": (1, 255), "MAX": (1, 255), "MEDIAN": (1, 255),
    "COUNT": (1, 255), "COUNTA": (1, 255), "ROUND": (1, 2), "ABS": (1, 1),
    "RANK": (2, 3), "LARGE": (2, 2), "SMALL": (2, 2), "QUARTILE": (2, 2), "IRR": (1, 1),
}
_LISTS = {"SUM", "AVERAGE", "MIN", "MAX", "MEDIAN", "COUNT", "COUNTA"}
_RANGE_AT = {"RANK": 1, "LARGE": 0, "SMALL": 0, "QUARTILE": 0, "IRR": 0}

_SPACE = re.compile(r"[ \t\r\n]*")
_CALL = re.compile(r"([A-Za-z]+)[ \t\r\n]*\(")
_SHEET = re.compile(r"(?:'((?:[^'\[\]:\\/?*|\x00-\x1f]|'')+)'|([^\W\d][\w.]*))!")
_CELL = r"(\$?)([A-Za-z]{1,3})(\$?)([1-9][0-9]{0,6})(?![\w.!(\[])"
_REF = re.compile(_CELL)
_RANGE_END = re.compile(r"[ \t\r\n]*:[ \t\r\n]*" + _CELL)
_NUMBER = re.compile(r"((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)(?![\w.])")


class FormulaError(ValueError):
    """An error a spreadsheet shows in the cell, such as ``#DIV/0!``."""

    @property
    def code(self) -> str:
        return str(self)


class NotCalculated(Exception):
    """The value is left for the spreadsheet app: a cycle, too much work, or text it converts."""


class OpaqueText(str):
    """A cell known to hold no number, whose content was not read."""


@dataclass(frozen=True)
class Number:
    text: str


@dataclass(frozen=True)
class Reference:
    """One cell, or a range when ``last`` is another cell. Cells are ``(column, row)`` from 1."""
    sheet: str | None
    text: str
    first: tuple[int, int]
    last: tuple[int, int]


@dataclass(frozen=True)
class Signed:
    signs: str
    value: Node


@dataclass(frozen=True)
class Group:
    value: Node


@dataclass(frozen=True)
class Chain:
    """Operators of one precedence, applied left to right (powers too, as in Excel)."""
    first: Node
    rest: tuple[tuple[str, Node], ...]


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple[Node, ...]


Node = Number | Reference | Signed | Group | Chain | Call
Value = float | str | FormulaError | NotCalculated | None
Cell = tuple[str, int, int]


class _Parser:
    def __init__(self, source: str) -> None:
        self.source, self.at, self.depth = source, 0, 0
        self.space()

    def space(self) -> None:
        self.at = _SPACE.match(self.source, self.at).end()

    def take(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        found = pattern.match(self.source, self.at)
        if found:
            self.at = found.end()
            self.space()
        return found

    def one_of(self, chars: str) -> str:
        char = self.source[self.at:self.at + 1]
        if not char or char not in chars:
            return ""
        self.at += 1
        self.space()
        return char

    def chain(self, operand: Callable[[], Node], operators: str) -> Node:
        first = operand()
        rest = []
        while operator := self.one_of(operators):
            rest.append((operator, operand()))
        return Chain(first, tuple(rest)) if rest else first

    def expression(self) -> Node:
        self.depth += 1
        if self.depth > MAX_FORMULA_DEPTH:
            raise FormulaError("#LIMIT!")
        node = self.chain(lambda: self.chain(lambda: self.chain(self.signed, "^"), "*/"), "+-")
        self.depth -= 1
        return node

    def signed(self) -> Node:
        signs = ""
        while sign := self.one_of("+-"):
            signs += sign
        node = self.primary()
        return Signed(signs, node) if signs else node

    def primary(self) -> Node:
        if self.one_of("("):
            inner = self.expression()
            self.close()
            return Group(inner)
        if call := self.take(_CALL):
            return self.call(call.group(1).upper())
        if node := self.reference():
            if node.first != node.last or ":" in node.text:
                raise FormulaError("#FORMULA!")  # a range is only a function's argument
            return node
        if number := self.take(_NUMBER):
            return _number(number.group(1))
        raise FormulaError("#NAME?" if self.source[self.at:self.at + 1].isalpha() else "#FORMULA!")

    def close(self) -> None:
        if not self.one_of(")"):
            raise FormulaError("#FORMULA!")

    def call(self, name: str) -> Node:
        if name not in _FUNCTIONS:
            raise FormulaError("#NAME?")
        fewest, most = _FUNCTIONS[name]
        args: list[Node] = []
        while True:
            start = self.at
            range_at = _RANGE_AT.get(name)
            node = self.reference() if name in _LISTS or range_at == len(args) else None
            if node is not None and self.source[self.at:self.at + 1] not in (",", ")"):
                self.at, node = start, None  # the start of a longer expression
            if node is None:
                if range_at == len(args):
                    raise FormulaError("#FORMULA!")
                node = self.expression()
            args.append(node)
            if not self.one_of(","):
                break
        self.close()
        if not fewest <= len(args) <= most:
            raise FormulaError("#FORMULA!")
        if name == "ROUND" and len(args) == 1:
            args.append(Number("0"))  # Excel requires the digits
        return Call(name, tuple(args))

    def reference(self) -> Reference | None:
        start = self.at
        sheet = _SHEET.match(self.source, self.at)
        if sheet:
            self.at = sheet.end()
        first = _REF.match(self.source, self.at)
        if first is None:
            self.at = start
            return None
        self.at = first.end()
        last = _RANGE_END.match(self.source, self.at)
        if last:
            self.at = last.end()
        text = _cell_text(first) + (":" + _cell_text(last) if last else "")
        node = Reference(
            (sheet.group(1).replace("''", "'") if sheet.group(1) else sheet.group(2)) if sheet else None,
            text, _position(first), _position(last or first))
        self.space()
        return node


def _cell_text(match: re.Match[str]) -> str:
    return "".join(match.groups()).upper()


def _position(match: re.Match[str]) -> tuple[int, int]:
    column = 0
    for letter in match.group(2).upper():
        column = column * 26 + ord(letter) - 64
    row = int(match.group(4))
    if column > MAX_COLUMN or row > MAX_ROW:
        raise FormulaError("#NAME?")
    return column, row


def _number(text: str) -> Number:
    if not math.isfinite(float(text)):
        raise FormulaError("#NUM!")
    mantissa, _e, exponent = text.lower().partition("e")
    whole, _dot, fraction = mantissa.partition(".")
    return Number((whole.lstrip("0") or "0") + ("." + fraction if fraction else "")
                  + (f"E{int(exponent):+d}" if exponent else ""))


def parse_formula(text: str) -> Node:
    """The parsed ``=...`` text; FormulaError when it is outside the grammar."""
    if not text.startswith("="):
        raise FormulaError("#FORMULA!")
    if len(text) > MAX_FORMULA_CHARS:
        raise FormulaError("#LIMIT!")
    parser = _Parser(text[1:])
    node = parser.expression()
    if parser.at != len(parser.source):
        raise FormulaError("#FORMULA!")
    return node


def sheet_index(titles: Iterable[str]) -> dict[str, str]:
    """Sheet names as a formula may spell them (any letter case) -> the workbook's own title."""
    return {title.lower(): title for title in titles}


def bind_sheets(node: Node, sheets: Mapping[str, str]) -> Node:
    """*node* with each sheet named as the workbook names it; FormulaError for an unknown one."""
    if isinstance(node, Reference):
        if node.sheet is None:
            return node
        title = sheets.get(node.sheet.lower())
        if title is None:
            raise FormulaError("#REF!")
        return Reference(title, node.text, node.first, node.last)
    if isinstance(node, Signed):
        return Signed(node.signs, bind_sheets(node.value, sheets))
    if isinstance(node, Group):
        return Group(bind_sheets(node.value, sheets))
    if isinstance(node, Chain):
        return Chain(bind_sheets(node.first, sheets),
                     tuple((op, bind_sheets(item, sheets)) for op, item in node.rest))
    if isinstance(node, Call):
        return Call(node.name, tuple(bind_sheets(arg, sheets) for arg in node.args))
    return node


def formula_text(node: Node) -> str:
    """The text written into the formula cell, without the leading ``=``."""
    if isinstance(node, Number):
        return node.text
    if isinstance(node, Reference):
        return node.text if node.sheet is None else "'" + node.sheet.replace("'", "''") + "'!" + node.text
    if isinstance(node, Signed):
        return node.signs + formula_text(node.value)
    if isinstance(node, Group):
        return f"({formula_text(node.value)})"
    if isinstance(node, Chain):
        return formula_text(node.first) + "".join(op + formula_text(item) for op, item in node.rest)
    return f"{node.name}({','.join(map(formula_text, node.args))})"


def _references(node: Node) -> Iterator[Reference]:
    if isinstance(node, Reference):
        yield node
    elif isinstance(node, Signed | Group):
        yield from _references(node.value)
    elif isinstance(node, Chain):
        yield from _references(node.first)
        for _op, item in node.rest:
            yield from _references(item)
    elif isinstance(node, Call):
        for arg in node.args:
            yield from _references(arg)


# ── Results ──────────────────────────────────────────────────────────────────────────

def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise FormulaError("#NUM!")
    return value + 0.0  # no minus zero


def _add(left: float, right: float) -> float:
    total = left + right
    # Excel shows 0 when a sum cancels out to rounding noise, so a balance check reads 0.
    return 0.0 if abs(total) < 2 ** -48 * max(abs(left), abs(right)) else total


def _power(base: float, exponent: float) -> float:
    if base == 0 and exponent <= 0:
        raise FormulaError("#NUM!" if exponent == 0 else "#DIV/0!")
    try:
        result = base ** exponent
    except OverflowError:
        raise FormulaError("#NUM!") from None
    if isinstance(result, complex):
        raise FormulaError("#NUM!")
    return result


def _round(value: float, digits: float) -> float:
    places = max(-400, min(400, int(digits)))
    # Half away from zero on the 15 digits a spreadsheet keeps, so 1.005 rounds to 1.01.
    shifted = Decimal(f"{abs(value):.14e}").scaleb(places)
    if shifted.adjusted() >= 15:
        return value
    return math.copysign(float(shifted.quantize(Decimal(1), ROUND_HALF_UP).scaleb(-places)), value)


def _irr(flows: list[float]) -> float:
    if not any(flow > 0 for flow in flows) or not any(flow < 0 for flow in flows):
        raise FormulaError("#NUM!")
    rate = 0.1  # Excel's own first guess
    try:
        for _attempt in range(100):
            value = sum(flow / (1 + rate) ** year for year, flow in enumerate(flows))
            slope = -sum(year * flow / (1 + rate) ** (year + 1) for year, flow in enumerate(flows))
            following = rate - value / slope
            if following <= -1:
                following = (rate - 1) / 2
            if abs(following - rate) < 1e-12:
                return following
            rate = following
    except (OverflowError, ZeroDivisionError):
        pass  # no rate found: the error below
    raise FormulaError("#NUM!")


def _statistic(name: str, numbers: list[float]) -> float:
    if name == "SUM":
        total = 0.0
        for number in numbers:
            total = _add(total, number)
        return total
    if not numbers:
        if name in ("MIN", "MAX"):
            return 0.0
        raise FormulaError("#DIV/0!" if name == "AVERAGE" else "#NUM!")
    if name == "AVERAGE":
        return _statistic("SUM", numbers) / len(numbers)
    if name == "MEDIAN":
        return _quartile(numbers, 2)
    return min(numbers) if name == "MIN" else max(numbers)


def _quartile(numbers: list[float], quart: float) -> float:
    if not numbers or not 0 <= int(quart) <= 4:
        raise FormulaError("#NUM!")
    ordered = sorted(numbers)
    whole, part = divmod((len(ordered) - 1) * int(quart), 4)
    low = ordered[whole]
    return low + (ordered[whole + 1] - low) * part / 4 if part else low


class _Workbook:
    def __init__(self, cells: Mapping[Cell, Value], formulas: Mapping[Cell, Node]) -> None:
        self.cells, self.formulas = cells, formulas
        self.results: dict[Cell, Value] = {}
        self.reads = 0
        self.extent: dict[str, tuple[int, int]] = {}
        for sheet, column, row in [*cells, *formulas]:
            width, height = self.extent.get(sheet, (0, 0))
            self.extent[sheet] = (max(width, column), max(height, row))

    def keys(self, reference: Reference, home: str) -> Iterator[Cell]:
        """The cells of *reference* that lie within the used part of its sheet."""
        sheet = reference.sheet or home
        width, height = self.extent.get(sheet, (0, 0))
        (c0, r0), (c1, r1) = reference.first, reference.last
        columns = range(min(c0, c1), min(max(c0, c1), width) + 1)
        rows = range(min(r0, r1), min(max(r0, r1), height) + 1)
        self.reads += len(columns) * len(rows)
        if self.reads > _MAX_CELL_READS:
            raise NotCalculated
        return ((sheet, column, row) for row in rows for column in columns)

    def read(self, key: Cell) -> float | str | None:
        value = self.results.get(key, NotCalculated()) if key in self.formulas else self.cells.get(key)
        if isinstance(value, FormulaError | NotCalculated):
            raise type(value)(*value.args)
        return value

    def values(self, reference: Reference, home: str) -> list[float | str | None]:
        return [self.read(key) for key in self.keys(reference, home)]

    def cell(self, reference: Reference, home: str) -> float | str | None:
        return next(iter(self.values(reference, home)), None)

    def number(self, node: Node, home: str) -> float:
        if isinstance(node, Number):
            return float(node.text)
        if isinstance(node, Reference):
            value = self.cell(node, home)
            if isinstance(value, str):
                # Excel converts text such as "10%" or a date here; leave that to it.
                if isinstance(value, OpaqueText) or any(char.isdigit() for char in value):
                    raise NotCalculated
                raise FormulaError("#VALUE!")
            return value or 0.0
        if isinstance(node, Signed):
            value = self.number(node.value, home)
            return -value if node.signs.count("-") % 2 else value
        if isinstance(node, Group):
            return self.number(node.value, home)
        if isinstance(node, Call):
            return _finite(self.call(node, home))
        total = self.number(node.first, home)
        for operator, item in node.rest:
            value = self.number(item, home)
            if operator == "/" and value == 0:
                raise FormulaError("#DIV/0!")
            total = _finite(_add(total, value) if operator == "+" else _add(total, -value) if operator == "-"
                            else total * value if operator == "*" else total / value if operator == "/"
                            else _power(total, value))
        return total

    def call(self, node: Call, home: str) -> float:
        name, args = node.name, node.args
        if name in _LISTS:
            numbers: list[float] = []
            filled = 0
            counting = name in ("COUNT", "COUNTA")  # these count past an error instead of showing it
            for arg in args:
                if isinstance(arg, Reference):
                    for key in self.keys(arg, home):
                        try:
                            value = self.read(key)
                        except FormulaError:
                            if not counting:
                                raise
                            value = OpaqueText()
                        filled += value is not None
                        if value is not None and not isinstance(value, str):
                            numbers.append(value)
                else:
                    filled += 1
                    try:
                        numbers.append(self.number(arg, home))
                    except FormulaError:
                        if not counting:
                            raise
            if counting:
                return float(filled if name == "COUNTA" else len(numbers))
            return _statistic(name, numbers)
        at = _RANGE_AT.get(name)
        if at is None:
            value = self.number(args[0], home)
            return abs(value) if name == "ABS" else _round(value, self.number(args[1], home))
        given = [self.number(arg, home) for index, arg in enumerate(args) if index != at]
        table = [value for value in self.values(args[at], home) if value is not None and not isinstance(value, str)]
        if name == "IRR":
            return _irr(table)
        if name == "QUARTILE":
            return _quartile(table, given[0])
        if name == "RANK":
            if given[0] not in table:
                raise FormulaError("#N/A")
            ascending = len(given) > 1 and given[1] != 0
            return 1.0 + sum(value < given[0] if ascending else value > given[0] for value in table)
        if given[0] != int(given[0]) or not 1 <= given[0] <= len(table):
            raise FormulaError("#NUM!")
        return sorted(table, reverse=name == "LARGE")[int(given[0]) - 1]

    def result(self, key: Cell) -> Value:
        node = self.formulas[key]
        try:
            if isinstance(node, Reference):  # a link shows what the other cell shows
                value = self.cell(node, key[0])
                if isinstance(value, OpaqueText):
                    raise NotCalculated
                return 0.0 if value is None else value
            return self.number(node, key[0])
        except (FormulaError, NotCalculated) as unavailable:
            return unavailable.with_traceback(None)

    def waiting(self, key: Cell) -> list[Cell]:
        """The formula cells *key* reads that have no result yet."""
        try:
            return [cell for reference in _references(self.formulas[key])
                    for cell in self.keys(reference, key[0])
                    if cell in self.formulas and cell not in self.results]
        except NotCalculated:
            return []


def calculate(cells: Mapping[Cell, Value], formulas: Mapping[Cell, Node]) -> dict[Cell, Value]:
    """The value of every formula cell; ``NotCalculated`` where a spreadsheet app has to work it out."""
    book = _Workbook(cells, formulas)
    for start in formulas:
        # An explicit stack: a rollforward may link a thousand rows, each to the one above.
        stack, path = [start], set()
        while stack:
            key = stack[-1]
            if key in book.results:
                stack.pop()
            elif key in path:  # everything it reads has a result, or reads it back
                book.results[key] = book.result(key)
                path.discard(key)
                stack.pop()
            else:
                path.add(key)
                stack += [cell for cell in book.waiting(key) if cell not in path]
    return book.results


def shifted(node: Node, columns: int, rows: int) -> Node:
    """*node* as the same formula stands *columns* to the right and *rows* down of where it was written;
    FormulaError when that leaves the sheet."""
    if isinstance(node, Reference):
        ends = [(end, _moved(end, columns, rows)) for end in _REF.finditer(node.text)]
        text = ":".join(f"{end.group(1)}{_letters(column)}{end.group(3)}{row}" for end, (column, row) in ends)
        return Reference(node.sheet, text, ends[0][1], ends[-1][1])
    if isinstance(node, Signed):
        return Signed(node.signs, shifted(node.value, columns, rows))
    if isinstance(node, Group):
        return Group(shifted(node.value, columns, rows))
    if isinstance(node, Chain):
        return Chain(shifted(node.first, columns, rows), tuple((op, shifted(item, columns, rows)) for op, item in node.rest))
    if isinstance(node, Call):
        return Call(node.name, tuple(shifted(arg, columns, rows) for arg in node.args))
    return node


def _moved(end: re.Match[str], columns: int, rows: int) -> tuple[int, int]:
    column, row = _position(end)
    column, row = column + (0 if end.group(1) else columns), row + (0 if end.group(3) else rows)
    if not (1 <= column <= MAX_COLUMN and 1 <= row <= MAX_ROW):
        raise FormulaError("#REF!")
    return column, row


def _letters(column: int) -> str:
    letters = ""
    while column:
        column, letter = divmod(column - 1, 26)
        letters = chr(65 + letter) + letters
    return letters


Area = tuple[str, tuple[int, int], tuple[int, int]]
_TEXTS = re.compile(r'"(?:[^"]|"")*"')
_COLUMNS = re.compile(r"(\$?[A-Za-z]{1,3}):(\$?[A-Za-z]{1,3})(?![\w.!(\[])")
_ROWS = re.compile(r"(\$?)([1-9][0-9]{0,6}):(\$?)([1-9][0-9]{0,6})(?![\w.!(\[])")
_WORD = re.compile(r"[^\W\d][\w.]*")
_MAX_OTHER_CHARS = 8_192                 # Excel takes no longer formula
#: What these read is not told by the cells in their text.
_READS_ELSEWHERE = {"INDIRECT", "OFFSET", "ANCHORARRAY", "CELL", "LET", "LAMBDA"}


def named_areas(text: str, home: str, sheets: Mapping[str, str], columns: int = 0, rows: int = 0) -> list[Area] | None:
    """The cells that *text*, a formula outside the grammar on the sheet *home*, can read when it stands *columns* to
    the right and *rows* down of where it was written. None when its text does not tell: it has a name, a table, an
    error or a range that is worked out."""
    left = _TEXTS.sub(" ", text)
    if len(text) > _MAX_OTHER_CHARS or "[" in left or "#" in left:
        return None
    found: list[Area] = []
    at, before = 0, ""
    while at < len(left):
        title = _SHEET.match(left, at)
        sheet = home
        if title:
            sheet = sheets.get((title.group(1).replace("''", "'") if title.group(1) else title.group(2)).lower(), "")
            at = title.end()
        try:
            area, end = _area(left, at, columns, rows)
        except FormulaError:
            return None
        if area:
            found.append((sheet, *area))
            at, before = end, "cells"
        elif title or left[at] == "'" or not sheet:
            return None
        elif number := _NUMBER.match(left, at):
            at, before = number.end(), "number"
        elif word := _WORD.match(left, at):
            name, called = word[0].upper().rpartition(".")[2], left[word.end():].lstrip()[:1] == "("
            if (called and name in _READS_ELSEWHERE) or (not called and name not in ("TRUE", "FALSE")):
                return None
            at, before = word.end(), "word"
        elif left[at] == ":" and before in (")", "cells"):
            return None                         # as INDEX(...):A9 or A1:INDEX(...)
        else:
            before = before if left[at].isspace() else left[at]
            at += 1
    return found if all(sheet for sheet, _first, _last in found) else None


def _area(text: str, at: int, columns: int, rows: int) -> tuple[tuple[tuple[int, int], tuple[int, int]] | None, int]:
    """The cells named at *at*, as their first and their last, and where their name ends."""
    first = _REF.match(text, at)
    if first:
        last = _RANGE_END.match(text, first.end())
        return (_moved(first, columns, rows), _moved(last or first, columns, rows)), (last or first).end()
    if whole := _COLUMNS.match(text, at):
        ends = [_moved(_REF.match(end + "$1"), columns, 0)[0] for end in whole.groups()]
        return ((ends[0], 1), (ends[1], MAX_ROW)), whole.end()
    if whole := _ROWS.match(text, at):
        ends = [_moved(_REF.match(f"$A{whole[1]}{whole[2]}"), 0, rows)[1], _moved(_REF.match(f"$A{whole[3]}{whole[4]}"), 0, rows)[1]]
        return ((1, ends[0]), (MAX_COLUMN, ends[1])), whole.end()
    return None, at


def dependents(formulas: Mapping[Cell, Node], changed: Cell,
               others: Mapping[Cell, list[Area] | None] | None = None) -> set[Cell]:
    """The formula cells that read *changed*, directly or through others. *others*: what the formulas outside the
    grammar read; None is one that may read any cell.

    Every formula cell when there are too many links to follow.
    """
    areas = {key: [(ref.sheet or key[0], ref.first, ref.last) for ref in _references(node)]
             for key, node in formulas.items()}
    areas.update({key: read for key, read in (others or {}).items() if read is not None})
    found: set[Cell] = {key for key, read in (others or {}).items() if read is None}
    queue = [changed, *found]
    checks = 0
    while queue:
        sheet, column, row = queue.pop()
        checks += len(areas)
        if checks > _MAX_CELL_READS:
            return {*formulas, *(others or {})}
        readers = [key for key, read in areas.items() if any(
            sheet == title and min(c0, c1) <= column <= max(c0, c1) and min(r0, r1) <= row <= max(r0, r1)
            for title, (c0, r0), (c1, r1) in read)]
        for key in readers:
            del areas[key]
        found.update(readers)
        queue += readers
    return found
