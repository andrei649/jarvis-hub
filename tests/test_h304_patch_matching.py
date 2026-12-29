"""H304: a targeted edit lands where its text is, once, and nowhere else.

Every row goes the whole way: the ToolRPC call an agent makes, the card, the approved run and the bytes on disk.
A refused row leaves the file and the snapshots as they were.

``ORIGINAL`` has the matching cases of the product this contract is measured against, written anew from the behaviour
its own test file states (tests/tools/test_fuzzy_match.py, SHA-256 7ab6db89…6727, read 2026-12-28; no code of it is
here). ``STRICTER`` has the ones where Nerva refuses what the original takes, and why.
"""
from __future__ import annotations

import ast
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from agents.core.file_tools import FileScope, FileTools, SnapshotStore, register_file_tools
from agents.core.tool_rpc import ToolRPCServer


class Desk:
    """The tool server with the real file tools, and an owner who says yes to every card."""

    def __init__(self, tmp_path, **options):
        self.root, self.snaps = tmp_path / "files", tmp_path / "snaps"
        self.root.mkdir()
        self.cards, yes = [], object()
        self.server = ToolRPCServer(enqueue=self._card, execution_context_check=lambda context, _task: context is yes)
        self.tools = FileTools(FileScope([self.root]), snapshots=SnapshotStore(self.snaps), **options)
        register_file_tools(self.server, self.tools, enabled=True)
        self._yes = yes

    def _card(self, agent, kind, title, payload=None, **_more):
        self.cards.append(SimpleNamespace(id=len(self.cards) + 1, kind=kind, payload=payload, status="approved",
                                          decided_by="owner", agent=agent))
        return len(self.cards)

    def ask(self, args, name="a.txt") -> dict:
        return asyncio.run(self.server.handle({"tool": "file_patch", "args": {"path": name, **args}, "actor": "jarvis"}))

    def approve(self) -> dict:
        return asyncio.run(self.server.execute(self.cards[-1], execution_context=self._yes))

    def edit(self, before: bytes, args, name="a.txt") -> tuple[bytes, dict]:
        """The file after the edit, and what the agent is told: the result, or the refusal."""
        (self.root / name).write_bytes(before)
        kept = self.kept()
        said = self.ask(args, name)
        if said["reason"] == "approval_required":
            done = self.approve()
            said = done["result"] if done["status"] == "ok" else done
        after = (self.root / name).read_bytes()
        if not said.get("ok"):
            assert after == before and self.kept() == kept, "a refused edit left something behind"
            assert said.get("detail"), said
        return after, said

    def kept(self) -> list[str]:
        return sorted(p.name for p in self.snaps.rglob("*") if p.is_file())


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path)


def swap(old, new, **more) -> dict:
    return {"old_text": old, "new_text": new, **more}


def v4a(*lines, name="a.txt") -> dict:
    return {"patch": "\n".join(["*** Begin Patch", f"*** Update File: {name}", *lines, "*** End Patch"])}


B = "\\"
CALC = "class Calc:\n    def add(self, a, b):\n        result = a + b\n        return result\n"
TWO = "[a]\nthreads = 4\n\ntimeout = 30\n\n[b]\nthreads = 4\nretries = 2\ntimeout = 30\n\n[c]\nenabled = false\n"
WORKERS = "[worker1]\nthreads = 4\n\ntimeout = 30\n\n[worker2]\nthreads = 4\ntimeout = 30\n"
WRAPPED = "- Keep the original\n    sentence intact.\n\n- Keep the\n\toriginal sentence intact.  tail\n"
ROWS = "a = 1\nb = 2\ndef f():\n    a = 1\n    b = 2\nend\n"
SENTENCE = "Keep the original sentence intact."
CONF = "[db]\nhost = a\n\nport = 1\nuser = u\n"

#: (what the original's case is about, the file, the edit, the file after it or the reason it is refused)
ORIGINAL = {
    "one exact place": ("hello world", swap("hello", "hi"), "hi world"),
    "exact over several lines": ("line1\nline2\nline3", swap("line1\nline2", "replaced"), "replaced\nline3"),
    "only blank space": ("alpha\n   \nbeta\n", swap("   ", "XXX"), "bad_patch"),
    "old and new the same": ("abc", swap("abc", "abc"), "patch_changes_nothing"),
    "runs of spaces": ("def  foo(  x,  y  ):", swap("def foo( x, y ):", "def bar(x, y):"), "def bar(x, y):"),
    "the space after the place stays": ("foo   bar baz", swap("foo bar", "XY"), "XY baz"),
    "the space after the place stays, in code": ("result = compute(a,  b) + tail", swap("compute(a, b)", "compute(a, b, c)"),
                                                 "result = compute(a, b, c) + tail"),
    "a run of spaces inside the place": ("a = foo   + bar", swap("foo +", "XY"), "a = XY bar"),
    "a wrapped sentence": ("# Notes\r\n\r\n- \t Keep the original\r\n\tsentence intact.  \t stays.\r\n",
                           swap(SENTENCE, "Updated sentence."), "# Notes\r\n\r\n- \t Updated sentence.  \t stays.\r\n"),
    "a wrapped sentence and a Windows path": ("x\nKeep the\n\toriginal sentence intact.\ny\n",
                                              swap(SENTENCE, r"Use C:\reports\tmp for notes."), "x\nUse C:\\reports\\tmp for notes.\ny\n"),
    "a line end never takes the next indentation": ("class A:\r\n    def a(self):\r\n        pass\r\n", swap("def a(self):\n", "def b(self):\n"),
                                                    "class A:\r\n    def b(self):\r\n        pass\r\n"),
    "two wrapped sentences": (WRAPPED, swap(SENTENCE, "Updated."), "ambiguous_patch"),
    "two wrapped sentences, all of them": (WRAPPED, swap(SENTENCE, "Updated.", replace_all=True), "- Updated.\n\n- Updated.  tail\n"),
    "a blank line the edit leaves out": (CONF, swap("[db]\nhost = a\nport = 1", "[db]\nhost = a\nport = 2"), CONF.replace("= 1", "= 2")),
    "a blank line the edit leaves out, CRLF": (CONF.replace("\n", "\r\n"), swap("[db]\nhost = a\nport = 1", "[db]\nhost = a\nport = 2"),
                                               CONF.replace("= 1", "= 2").replace("\n", "\r\n")),
    "an empty line for a blank one in V4A": (CONF, v4a("@@", " [db]", " host = a", "", "-port = 1", "+port = 2"), CONF.replace("= 1", "= 2")),
    "a new line above or below a blank one": (TWO, swap("[a]\nthreads = 4\ntimeout = 30", "[a]\nthreads = 4\nretries = 2\ntimeout = 30"),
                                              "patch_unclear"),
    "a left-out blank line cannot send the edit elsewhere": (
        WORKERS, swap("[worker1]\nthreads = 4\ntimeout = 30", "[worker1]\nthreads = 4\ntimeout = 60"), WORKERS.replace("30", "60", 1)),
    "a blank line of typographic spaces": ("Keep this\n\u00a0\nparagraph.", swap("Keep this paragraph.", "Updated."), "patch_not_found"),
    "less indentation than the file": ("    def foo():\n        pass", swap("def foo():\n    pass", "def bar():\n    return 1"),
                                       "    def bar():\n        return 1"),
    "no indentation at all": (CALC, swap("result = a + b\nreturn result", "result = a + b\nresult *= 2\nreturn result"),
                              CALC.replace("b\n        r", "b\n        result *= 2\n        r")),
    "new blank lines stay empty": ("    a = 1\n    b = 2\n", swap("a = 1\nb = 2", "a = 1\n\nb = 99"), "    a = 1\n\n    b = 99\n"),
    "from the middle of a line": ("def f():\n        total = compute(a,  b)\n", swap("    compute(a, b)", "    compute(\n            a, b)"),
                                  "def f():\n        total = compute(\n            a, b)\n"),
    "a text that begins with line breaks": ("class A:\n    def f(self):\n        x = 1\n\n        return x\n",
                                            swap("\n\n    return x", "\n\n    return x + 1"),
                                            "class A:\n    def f(self):\n        x = 1\n\n        return x + 1\n"),
    "repeated text": ("aaa bbb aaa", swap("aaa", "ccc"), "ambiguous_patch"),
    "repeated text, all of it": ("aaa bbb aaa", swap("aaa", "ccc", replace_all=True), "ccc bbb ccc"),
    "text that overlaps itself": ("prefix aaaa suffix", swap("aa", "b"), "ambiguous_patch"),
    "text that overlaps itself, all of it": ("prefix aaaa suffix", swap("aa", "b", replace_all=True), "prefix bb suffix"),
    "each place keeps its own characters": ("Price \u2018old\u2019\u2014ready\nPrice 'old'\u2014ready\n",
                                            swap("Price 'old'--ready", "Price 'new'--ready", replace_all=True),
                                            "Price \u2018new\u2019\u2014ready\nPrice 'new'\u2014ready\n"),
    "a long dash": ("return value\u2014fallback", swap("return value--fallback", "return value or fallback"), "return value or fallback"),
    "an ellipsis stays": ("Wait for it\u2026and done", swap("Wait for it...and done", "Wait for it...then done"), "Wait for it\u2026then done"),
    "typographic lines around the change stay": ("L1 \u2014 dash\nL2 \u201cquoted\u201d\nL3 plain", swap('L1 -- dash\nL2 "quoted"\nL3 plain',
                                                 'L1 -- dash\nL2 "quoted"\nL3 changed'), "L1 \u2014 dash\nL2 \u201cquoted\u201d\nL3 changed"),
    "a minus sign": ("offset = value \u2212 1\nprint(offset)\n", swap("offset = value - 1", "offset = delta - 1"),
                     "offset = delta \u2212 1\nprint(offset)\n"),
    "an ideographic space": ("標題\u3000第一章\nbody\n", swap("標題 第一章", "標題 第二章"), "標題\u3000第二章\nbody\n"),
    "the same first and last line around other text": ("class Foo:\n    done = 'x'\n    here = 'y'\n    pass\n",
                                                       swap("class Foo:\n    x = 1\n    y = 2\n    pass", "replaced"), "patch_not_found"),
    "half of the text is not there": ("config_value = 100\nthreshold = 200\n", swap("config_value = 999\nunrelated", "config_value = 42\nunrelated"),
                                      "patch_not_found"),
    "similar places are not all changed": ("aX\nbY\naX\nbY\n", swap("aX\nbZ", "QQ\nRR", replace_all=True), "patch_not_found"),
    "an escaped quote the file does not have": ("line\n    x = 1\nline", swap(f"line\n  x = {B}'a{B}'\nline", f"line\n  x = {B}'b{B}'\nline"),
                                                "patch_not_found"),
    "an escaped quote the file has": (f"line\n    x = {B}'a{B}'\nline", swap(f"line\n  x = {B}'a{B}'\nline", f"line\n  x = {B}'b{B}'\nline"),
                                      f"line\n    x = {B}'b{B}'\nline"),
    "quotes escaped once too often": ("print('hello world')\nrest = 1\n", swap(f"print({B}'hello world{B}')\nrest = 1", f"print({B}'hello there{B}')\nrest = 1"),
                                      "print('hello there')\nrest = 1\n"),
    "a line break escaped once too often": ('def greet():\n    print("hi")\n', swap(f'def greet():{B}n    print("hi")', f'def greet():{B}n    print("ho")'),
                                            "patch_not_found"),
    "an escaped line break the code has": (f'def greet():\n    print("hi{B}n")\n    return 1\n',
                                           swap(f'def greet():\n  print("hi{B}n")\n  return 1', f'def greet():\n  print("ho{B}n")\n  return 1'),
                                           f'def greet():\n    print("ho{B}n")\n    return 1\n'),
    "a tab escaped once too often": ('def hello():\n\tprint("before")\n', swap(f'def hello():\n{B}tprint("before")\n', f'def hello():\n{B}tprint("after")\n'),
                                     'def hello():\n\tprint("after")\n'),
    "a CR escaped once too often": ("line1\r\nline2\r\n", swap(f"line1{B}r\nline2{B}r\n", f"replaced{B}r\n"), "replaced\r\n"),
    "an escaped line break in the new text": ("line1\nline2\n", swap("line1\nline2", f"alpha{B}nbeta"), f"alpha{B}nbeta\n"),
    "an escaped tab the code has": (f'sep = "{B}t"\n', swap(f'sep = "{B}t"\n', f'sep = "{B}tab"\n'), f'sep = "{B}tab"\n'),
    "doubled backslashes": (f'"C:{B}{B}Users{B}{B}x"\n"next line"\n', swap(f'"C:{B * 4}Users{B * 4}x"\n"next line"', f'"C:{B * 4}Users{B * 4}x"\n"new line"'),
                            "patch_not_found"),
    "fewer backslashes on purpose": (f'x = "a{B * 4}b"\ny = 1\n', swap(f'x = "a{B * 4}b"', f'x = "a{B * 2}b"'), f'x = "a{B * 2}b"\ny = 1\n'),
    "an indented block and its twin": (ROWS, swap("    a = 1\n    b = 2\n", "    a = 9\n    b = 2\n"), ROWS.replace("    a = 1", "    a = 9")),
    "an indented block and its twin, CRLF": (ROWS.replace("\n", "\r\n"), swap("    a = 1\n    b = 2", "    a = 9\n    b = 2"),
                                             ROWS.replace("    a = 1", "    a = 9").replace("\n", "\r\n")),
    "two copies with other line ends": ("x = 1\ny\nx = 1\r\nz\n", swap("x = 1\n", "x = 2\n"), "ambiguous_patch"),
    "two copies with other line ends, both": ("x = 1\ny\nx = 1\r\nz\n", swap("x = 1\n", "x = 2\n", replace_all=True), "x = 2\ny\nx = 2\r\nz\n"),
    "the copy with Windows line ends, by name": ("x = 1\ny\nx = 1\r\nz\n", swap("x = 1\r\n", "x = 2\r\n"), "x = 1\ny\nx = 2\r\nz\n"),
    "Windows line ends stay": ("folder=C:\\reports\r\n", swap("folder=C:\\reports\n", "folder=D:\\reports\n"), "folder=D:\\reports\r\n"),
    "new lines take the depth of the one they replace": ("if ready:\r\n    send()\r\n\r\nfinish()\r\n", swap("send()\n", "prepare()\nsend()\n"),
                                                         "if ready:\r\n    prepare()\r\n    send()\r\n\r\nfinish()\r\n"),
    "a whole line before the end of a longer word": ("total = 1  \r\nshow()\r\nsubtotal = 1\r\nshow()\r\n", swap("total = 1\nshow()", "total = 2\nshow()"),
                                                     "total = 2\r\nshow()\r\nsubtotal = 1\r\nshow()\r\n"),
    "a record that is missing, beside a similar one": ("head\n41\tAlice\nfoot", swap("head\n42\tAlice\nfoot", "head\n42\tBob\nfoot"), "patch_not_found"),
}

#: The original writes these. Each would change text that the owner never saw on the card.
STRICTER = {
    "a line the edit removes is another one in the file": (
        "def foo():\n    x = 1\n    y = 2\n    return x + y\n", swap("def foo():\n    x = 1\n    y = 9\n    return x + y", "def foo():\n    return 0"),
        "patch_not_found"),
    "a line the edit changes is only similar": (
        "alpha one\nbeta two\ngamma three\n", swap("alpha one\nbeta 2\ngamma three", "alpha one\nbeta TWO\ngamma three"), "patch_not_found"),
}

#: The V4A form and what else a drifting file brings.
MORE = {
    "a hunk that has moved since": ("new\n" * 40 + CALC, v4a("@@ -1,3 +1,3 @@ class Calc:", " def add(self, a, b):", "-    result = a + b", "+    result = b + a"),
                                    "new\n" * 40 + CALC.replace("a + b", "b + a")),
    "a hunk is whole lines": ("x = 10\nx = 1\n", v4a("@@", "-x = 1", "+x = 2"), "x = 10\nx = 2\n"),
    "a removed line leaves no empty one": ("a\nb\nc\n", v4a("@@", "-b"), "a\nc\n"),
    "a removed last line without a line end": ("a\nb", v4a("@@", "-b"), "a\n"),
    "a line added at the end": ("a\nb", v4a("@@", " b", "+c"), "a\nb\nc"),
    "a repeated hunk": ("def a():\n    go()\n\ndef b():\n    go()\n", v4a("@@", "-    go()", "+    stop()"), "ambiguous_patch"),
    "a repeated hunk below its function": ("def a():\n    go()\n\ndef b():\n    go()\n\ndef c():\n    go()\n", v4a("@@ def b():", "-    go()", "+    stop()"),
                                           "def a():\n    go()\n\ndef b():\n    stop()\n\ndef c():\n    go()\n"),
    "a hunk that shows the line it is below": ("def a():\n    go()\n\ndef b():\n    go()\n", v4a("@@ def b():", " def b():", "-    go()", "+    stop()"),
                                               "def a():\n    go()\n\ndef b():\n    stop()\n"),
    "a repeated hunk below a class and its method": (
        "class A:\n    def f(self):\n        go()\n\nclass B:\n    def f(self):\n        go()\n",
        v4a("@@ class B:", "@@     def f(self):", "-        go()", "+        stop()"),
        "class A:\n    def f(self):\n        go()\n\nclass B:\n    def f(self):\n        stop()\n"),
    "a repeated hunk below a repeated line": ("def a():\n    go()\n\ndef a():\n    go()\n", v4a("@@ def a():", "-    go()", "+    stop()"), "ambiguous_patch"),
    "twice in the function it names": ("def a():\n    go()\n    x()\n    go()\n", v4a("@@ def a():", "-    go()", "+    stop()"), "ambiguous_patch"),
    "below a line that is not there": ("def a():\n    go()\n", v4a("@@ def z():", "-    go()", "+    stop()"), "patch_not_found"),
    "of two places the one at the end": ("a\nb\na\n", v4a("@@", "-a", "+z", "*** End of File"), "a\nb\nz\n"),
    "the second change does not fit": ("one\ntwo\n", v4a("@@", "-one", "+1", "@@", "-three", "+3"), "patch_not_found"),
    "the second of a list does not fit": ("one\ntwo\n", {"patches": [swap("one", "1"), swap("three", "3")]}, "patch_not_found"),
    "the second of a list is repeated": ("one\ntwo\ntwo\n", {"patches": [swap("one", "1"), swap("two", "2")]}, "ambiguous_patch"),
    "a patch that was cut off": ("a\nb\n", {"patch": "*** Begin Patch\n@@\n-a\n+z\n@@\n-b"}, "invalid_v4a_patch"),
    "a change above the first @@": ("a\nb\n", {"patch": "-a\n+z\n@@\n-b\n+y\n"}, "invalid_v4a_patch"),
    "a line after the end": ("a\nb\n", {"patch": "*** Begin Patch\n@@\n-a\n+z\n*** End Patch\n-b\n"}, "invalid_v4a_patch"),
    "a place that marks no change": ("a\nb\n", v4a("@@", " a", " b"), "invalid_v4a_patch"),
    "an @@ line with nothing below it": ("a\nb\n", v4a("@@", "-a", "+z", "@@ b"), "invalid_v4a_patch"),
    "a form feed is not a line end": ("a\x0cb\nc\u2028d\n", v4a("@@", " a\x0cb", "-c\u2028d", "+e"), "a\x0cb\ne\n"),
    "a byte order mark stays": ("\ufeffimport os\nx = 1\n", v4a("@@", "-import os", "+import sys", " x = 1"), "\ufeffimport sys\nx = 1\n"),
    "spaces for the file's tabs": ("def f():\n\tif a:\n\t\tgo()\n", swap("    if a:\n        go()", "    if a:\n        if b:\n            go()"),
                                   "def f():\n\tif a:\n\t\tif b:\n\t\t\tgo()\n"),
    "only the first line lost its indentation": (CALC, swap("result = a + b\n        return result", "result = a + b\n        log()\n        return result"),
                                                 CALC.replace("b\n        r", "b\n        log()\n        r")),
    "new text that already has the file's indentation": (CALC, swap("result = a + b\nreturn result", "        result = a + b\n        return -result"),
                                                         CALC.replace("return r", "return -r")),
    "wrapped in a block, from less indentation": (CALC, swap("result = a + b\nreturn result", "if a:\n    result = a + b\nreturn result"),
                                                  CALC.replace("        result = a + b", "        if a:\n            result = a + b")),
    "one line becomes a block": (CALC, swap("return result", "if result:\n    return result"),
                                 CALC.replace("return result", "if result:\n            return result")),
    "one line, then lines that already have the file's depth": (CALC, swap("result = a + b", "if a:\n            result = a + b\n        log()"),
                                                               CALC.replace("result = a + b", "if a:\n            result = a + b\n        log()")),
    "one line, then lines at two depths": (CALC, swap("return result", "log()\n        return result\n\ndef top():\n    return 1"), "patch_unclear"),
    "one line, then a block at two depths": (CALC, swap("return result", "if a:\n            return result\n\ndef top():\n    return 1"), "patch_unclear"),
    "one line, then a function that may stand outside": (CALC, swap("return result", "return result\n\n\ndef top():\n    return 1"), "patch_unclear"),
    "a line that is not exact, then lines at two depths": (
        CALC, swap("result = a +  b", "log()\n        result = a - b\ntop()"), "patch_unclear"),
    "a line that is not exact, then a line that has the file's depth": (
        CALC, swap("result = a +  b", "result = a - b\n        log()"), CALC.replace("a + b", "a - b\n        log()")),
    "a hunk of one line that has no indentation, then a line that has it": (
        CALC, v4a("@@", "-result = a + b", "+result = a - b", "+        log()"), CALC.replace("a + b", "a - b\n        log()")),
    "the same with the indentation of the line": (CALC, swap("        return result", "        return result\n\n\ndef top():\n    return 1"),
                                                  CALC + "\n\ndef top():\n    return 1\n"),
    "only the first line lost its indentation, and a space differs": (
        CALC, swap("result = a +  b\n        return result", "result = a +  b\n        return -result\n\ntotal = 1"),
        CALC.replace("return result", "return -result") + "\ntotal = 1\n"),
    "a depth the edit does not explain": ("  a:\n      b\n", swap("a:\n   b", "a:\n   b\n  c"), "patch_unclear"),
    "loosely repeated": ("  go( 1)\nx\n    go(  1)\n", swap("go(   1)", "stop()"), "ambiguous_patch"),
}


def check(desk, before, args, expected):
    after, said = desk.edit(before.encode(), args)
    if after == before.encode():
        assert said["reason"] == expected, said
    else:
        assert after.decode() == expected, said


@pytest.mark.parametrize("case", ORIGINAL)
def test_the_original_matching_cases_have_the_same_outcome(desk, case):
    check(desk, *ORIGINAL[case])


@pytest.mark.parametrize("case", STRICTER)
def test_text_that_is_only_similar_is_refused_and_says_where_it_differs(desk, case):
    check(desk, *STRICTER[case])
    assert "closest text begins at line 1 and differs from line" in desk.edit(STRICTER[case][0].encode(), STRICTER[case][1])[1]["detail"]


@pytest.mark.parametrize("case", MORE)
def test_a_shifted_or_malformed_edit_lands_right_or_not_at_all(desk, case):
    check(desk, *MORE[case])


def test_repeated_text_is_sent_back_before_the_owner_is_asked_and_says_where(desk):
    (desk.root / "a.txt").write_bytes(b"go()\nx\ngo()\n")
    for args in (swap("go()", "stop()"), v4a("@@", "-go()", "+stop()"), {"patches": [swap("x", "y"), swap("go()", "stop()")]}):
        said = desk.ask(args)
        assert said["reason"] == "ambiguous_patch" and "lines 1 and 3" in said["detail"], said
    assert desk.cards == [] and desk.kept() == []
    # The ways out that the refusal names.
    assert desk.edit(b"go()\nx\ngo()\n", swap("x\ngo()", "x\nstop()"))[0] == b"go()\nx\nstop()\n"
    assert desk.edit(b"go()\nx\ngo()\n", swap("go()", "stop()", replace_all=True))[0] == b"stop()\nx\nstop()\n"


def test_text_that_is_repeated_only_after_the_card_was_filed_is_refused_when_it_runs(desk):
    (desk.root / "a.txt").write_bytes(b"go()\nx\n")
    assert desk.ask(swap("go()", "stop()"))["reason"] == "approval_required"
    (desk.root / "a.txt").write_bytes(b"go()\nx\ngo()\n")
    done = desk.approve()
    assert done["reason"] == "ambiguous_patch" and "lines 1 and 3" in done["detail"], done
    assert (desk.root / "a.txt").read_bytes() == b"go()\nx\ngo()\n" and desk.kept() == []


def test_the_result_says_that_the_text_was_not_found_word_for_word_and_where(desk):
    after, said = desk.edit(CALC.encode(), swap("result = a + b\nreturn result", "result = b + a\nreturn result"), "calc.py")
    assert said["fuzzy_matched"] is True and said["matched_by"] == ["indentation"] and said["matched_lines"] == [[3, 4]]
    assert "indentation" in said["match_note"] and said["syntax_ok"] is True and "+        result = b + a" in said["diff"]
    ast.parse(after)
    exact = desk.edit(after, swap("b + a", "a - b"), "calc.py")[1]
    assert exact["fuzzy_matched"] is False and "match_note" not in exact and exact["matched_lines"] == [[3, 3]]


def test_an_exact_edit_that_moves_the_new_lines_to_the_files_depth_says_so(desk):
    after, said = desk.edit(CALC.encode(), swap("return result", "log()\nreturn result"))
    assert after.decode() == CALC.replace("return result", "log()\n        return result")
    assert said["fuzzy_matched"] is False and "indentation of line 4" in said["match_note"], said


def test_a_file_the_checker_cannot_read_is_still_reported_as_written(desk):
    deep = "[" * 100_000
    after, said = desk.edit(b"x\n", swap("x", deep), "deep.json")
    assert said["ok"] is True and after.startswith(b"[[") and said["syntax_checked"] is False
    after, said = desk.edit("\ufeffx = 1\n".encode(), swap("x = 1", "x = 2"), "mark.py")
    assert said["syntax_ok"] is True, said


def test_a_large_file_full_of_near_matches_is_answered_soon(tmp_path):
    desk = Desk(tmp_path)
    body = b"    }\n" * 60_000 + b"end\n"
    started = time.process_time()
    _after, said = desk.edit(body, swap("  }\n" * 1_500 + "never", "x"))
    assert said["reason"] == "patch_not_found"
    assert desk.edit(b"} \n\n" * 60_000, swap("}\n" * 1_500, "x\n"))[1]["reason"] == "ambiguous_patch"
    assert desk.edit(b"a" * 1_000_000, swap("a", "b"))[1]["reason"] == "ambiguous_patch"
    assert time.process_time() - started < 8


def test_the_look_before_the_card_does_not_hold_the_hub(desk):
    """It runs on the event loop, so a small call must not buy seconds of it."""
    lines = [*["-}"] * 1_500, *["+}" if i % 3 else "+q" for i in range(1_500)], " z"]
    (desk.root / "a.txt").write_bytes(b"}\n" * 1_500 + b"z\n")
    (desk.root / "b.txt").write_bytes(b"}\n" * 900_000)
    many = [swap(f"never {i}", "x") for i in range(63)]
    started = time.process_time()
    for args, name in ((v4a("@@", *lines), "a.txt"), (v4a("@@", *[" }"] * 2_000, "-never", name="b.txt"), "b.txt"),
                       ({"patches": [swap("}\nz", "z"), *many]}, "a.txt")):
        assert desk.ask(args, name)["reason"] == "approval_required", name
    assert time.process_time() - started < 2.5


# ── the card ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args, says", [
    (swap("result = a + b", "result = b + a"), None),
    (swap("result  =  a + b\nreturn result", "result = b + a\nreturn result"), "number of spaces"),
    (swap("return result", "log()\nreturn result"), "indentation of line 4"),
    (swap("nothing like it", "x"), "would be refused (patch_not_found)"),
])
def test_the_owner_reads_before_the_yes_how_the_text_was_found(desk, monkeypatch, args, says):
    from agents.core.routers import autonomy

    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(desk.root))
    (desk.root / "a.txt").write_text(CALC, encoding="utf-8")
    assert desk.ask(args)["reason"] == "approval_required"
    card = {"id": 7, "kind": "toolrpc.file_patch", "title": "Edit", "status": "blocked", "risk_tier": 3, "payload": desk.cards[0].payload}
    queue = SimpleNamespace(get=lambda _id: card)
    monkeypatch.setattr(autonomy, "require_component", lambda *_a: (None, queue, None))

    def match() -> str:
        rows = json.loads(asyncio.run(autonomy.autonomy_task_preview(7)).body)["effects"]
        return "".join(row["value"] for row in rows if row["field"].startswith("match"))

    assert (says in match()) if says else match() == ""
    card["status"] = "done"             # decided: what the file is now says nothing about it
    assert match() == ""
