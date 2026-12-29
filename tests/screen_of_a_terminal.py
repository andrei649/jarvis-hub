"""A small terminal for tests: what a program wrote, as rows and a cursor, and what the terminal answers.

It knows the sequences the chat's line editor writes and fails on any other, so a test that looks at
its rows sees what a person sees. A letter is as wide as :func:`agents.cli.repl.display_width` says.
"""
from __future__ import annotations

import re

from agents.cli.repl import display_width

_TOKEN = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z])|\x1b\]52;c;([^\x07]*)\x07|(\r)|(\n)|([^\x00-\x1f\x7f])", re.DOTALL)


class Screen:
    def __init__(self, columns: int = 40, lines: int = 12, *, answers: bool = True) -> None:
        self.columns, self.lines, self.answers = columns, lines, answers
        self.cells = [[" "] * columns for _ in range(lines)]
        self.row = self.col = 0
        self.scrolled: list[str] = []
        self.modes: dict[str, bool] = {}
        self.typed: list[bytes] = []                   # what the terminal says back
        self.copied: list[str] = []

    def write(self, text: str) -> None:
        at = 0
        while at < len(text):
            match = _TOKEN.match(text, at)
            assert match, f"the terminal does not know {text[at:at + 12]!r}"
            at = match.end()
            parameters, final, copied, back, down, letter = match.groups()
            if final:
                self._command(parameters, final)
            elif copied is not None:
                self.copied.append(copied)
            elif back:
                self.col = 0
            elif down:
                self.col = 0                           # the driver of the terminal adds the return
                self._down()
            else:
                self._put(letter)

    def _down(self) -> None:
        if self.row == self.lines - 1:
            self.scrolled.append("".join(self.cells.pop(0)).rstrip())
            self.cells.append([" "] * self.columns)
        else:
            self.row += 1

    def _put(self, letter: str) -> None:
        wide = display_width(letter)
        if not wide:
            if self.col:
                self.cells[self.row][self.col - 1] += letter
            return
        if self.col + wide > self.columns:
            self.col = 0
            self._down()
        self.cells[self.row][self.col] = letter
        if wide == 2:
            self.cells[self.row][self.col + 1] = ""
        self.col += wide

    def _command(self, parameters: str, final: str) -> None:
        number = int(parameters) if parameters.isdigit() else 1
        if final == "A":
            self.row = max(self.row - number, 0)
        elif final == "C":
            self.col = min(self.col + number, self.columns - 1)
        elif final == "J" and parameters == "":
            self.cells[self.row][self.col:] = [" "] * (self.columns - self.col)
            for row in range(self.row + 1, self.lines):
                self.cells[row] = [" "] * self.columns
        elif final == "K":
            self.cells[self.row][self.col:] = [" "] * (self.columns - self.col)
        elif final == "J" and parameters == "2":
            self.cells = [[" "] * self.columns for _ in range(self.lines)]
        elif final == "H" and parameters == "":
            self.row = self.col = 0
        elif final == "n" and parameters == "6":
            if self.answers:
                self.typed.append(f"\x1b[{self.row + 1};{self.col + 1}R".encode())
        elif final in "hl" and parameters.startswith("?"):
            self.modes[parameters[1:]] = final == "h"
        elif final != "m":
            raise AssertionError(f"the terminal does not know ESC[{parameters}{final}")

    def shown(self) -> list[str]:
        rows = ["".join(row).rstrip() for row in self.cells]
        while rows and not rows[-1]:
            rows.pop()
        return rows
