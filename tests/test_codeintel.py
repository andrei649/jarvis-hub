"""0.31 — Code Intelligence: read-only AST symbol index over Python source."""

import pytest

from agents.core.codeintel import build_index, search_symbols

_SAMPLE = '''\
"""module doc."""


def top_level(a, b):
    """Adds two things.

    second line ignored.
    """
    return a + b


async def fetch_it():
    pass


class Widget:
    """A widget."""

    def render(self):
        """Draw it."""
        return "x"

    async def reload(self):
        pass
'''


def _index(tmp_path):
    (tmp_path / "sample.py").write_text(_SAMPLE, encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "junk.py").write_text("def ignore_me(): pass\n", encoding="utf-8")
    return build_index(tmp_path)


def test_extracts_functions_classes_methods_with_kinds(tmp_path):
    idx = _index(tmp_path)
    by_qual = {s["qualname"]: s for s in idx["symbols"]}
    assert by_qual["top_level"]["kind"] == "function"
    assert by_qual["fetch_it"]["kind"] == "async_function"
    assert by_qual["Widget"]["kind"] == "class"
    assert by_qual["Widget.render"]["kind"] == "method"
    assert by_qual["Widget.reload"]["kind"] == "method"
    assert idx["by_kind"] == {"function": 1, "async_function": 1, "class": 1, "method": 2}


def test_doc_is_only_the_first_nonempty_line(tmp_path):
    idx = _index(tmp_path)
    top = next(s for s in idx["symbols"] if s["qualname"] == "top_level")
    assert top["doc"] == "Adds two things."          # not the whole docstring body
    assert top["lineno"] == 4 and top["file"] == "sample.py"


def test_skips_pycache_and_counts_files(tmp_path):
    idx = _index(tmp_path)
    assert idx["files_indexed"] == 1                  # __pycache__/junk.py skipped
    assert all("__pycache__" not in s["file"] for s in idx["symbols"])


def test_syntax_error_is_recorded_not_fatal(tmp_path):
    (tmp_path / "ok.py").write_text("def fine(): pass\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def oops(:\n", encoding="utf-8")
    idx = build_index(tmp_path)
    assert any(s["qualname"] == "fine" for s in idx["symbols"])   # good file still indexed
    assert any(e["file"] == "broken.py" for e in idx["errors"])   # bad file surfaced honestly


# ── search ────────────────────────────────────────────────────────────────────
def test_search_substring_and_kind_filter(tmp_path):
    idx = _index(tmp_path)
    assert {s["qualname"] for s in search_symbols(idx, "re")} == {"Widget.render", "Widget.reload"}
    assert [s["qualname"] for s in search_symbols(idx, "render", kind="method")] == ["Widget.render"]
    assert search_symbols(idx, "render", kind="class") == []     # kind filter excludes it


def test_search_ranks_exact_name_first_and_caps_limit(tmp_path):
    idx = _index(tmp_path)
    # exact-name match ranks ahead of a broader substring
    hits = search_symbols(idx, "Widget")
    assert hits[0]["qualname"] == "Widget"
    assert search_symbols(idx, "", limit=10) == []               # empty query → nothing
    assert len(search_symbols(idx, "e", limit=2)) <= 2           # limit respected


# ── DRA-15 backend defect 2: the index was one level deep, and blind to .venv312 ──
#
# `_symbols_in_source` walked `tree.body` plus one pass over each module-level class
# body. Everything deeper was absent: nested functions, closures, defs inside a
# module-level if/try/with, and classes nested in classes (skipped entirely, along with
# every method they hold). Measured on this repo before the fix: 267 of 6,007 function
# defs under agents/ were unindexed, so /api/codeintel/search answered count:0 for
# symbols that demonstrably exist — a miss that reads as "not in the repo" rather than
# "not indexed at this depth".

_NESTED = '''
def outer():
    def inner_closure():
        pass
    return inner_closure

if True:
    def defined_under_if():
        pass

try:
    class GuardedClass:
        def guarded_method(self):
            pass
except Exception:
    pass

class Outer:
    def method(self):
        def method_local():
            pass
        return method_local

    class Inner:
        def inner_method(self):
            pass
'''


def _names(tmp_path, source, fname="deep.py"):
    (tmp_path / fname).write_text(source, encoding="utf-8")
    from agents.core.codeintel.index import build_index
    idx = build_index(str(tmp_path))
    return {s["name"] for s in idx["symbols"]}, idx


def test_index_reaches_nested_and_conditionally_defined_symbols(tmp_path):
    names, idx = _names(tmp_path, _NESTED)
    for expected in ("outer", "inner_closure", "defined_under_if", "GuardedClass",
                     "guarded_method", "Outer", "method", "method_local", "Inner",
                     "inner_method"):
        assert expected in names, f"{expected!r} is defined but was not indexed"
    assert idx["errors"] == []


def test_nested_symbols_carry_a_qualname_that_locates_them(tmp_path):
    """A bare name is not enough: two `inner` defs in one file must be tellable apart."""
    _, idx = _names(tmp_path, _NESTED)
    q = {s["name"]: s["qualname"] for s in idx["symbols"]}
    assert q["inner_closure"] == "outer.inner_closure"
    assert q["method_local"] == "Outer.method.method_local"
    assert q["inner_method"] == "Outer.Inner.inner_method"
    assert q["guarded_method"] == "GuardedClass.guarded_method"


def test_a_virtualenv_is_skipped_by_its_marker_not_by_its_name(tmp_path):
    """.venv312 is this repo's actual venv and was not in the fixed name list, so 37,220
    of 53,641 indexed symbols were third-party site-packages. Skip on pyvenv.cfg."""
    from agents.core.codeintel.index import build_index

    (tmp_path / "mine.py").write_text("def project_symbol():\n    pass\n", encoding="utf-8")
    venv = tmp_path / ".venv312" / "lib" / "site-packages"
    venv.mkdir(parents=True)
    (tmp_path / ".venv312" / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    (venv / "vendored.py").write_text("def vendored_symbol():\n    pass\n", encoding="utf-8")

    names = {s["name"] for s in build_index(str(tmp_path))["symbols"]}
    assert "project_symbol" in names
    assert "vendored_symbol" not in names, "a virtualenv was indexed as project code"


# ── which changed functions call each other: read from the text, never guessed ──

def _flow(old: dict, new: dict) -> list[tuple[str, str, str]]:
    from agents.core.codeintel import analyse_changes

    files = [{"path": p, "old_path": p, "old": old.get(p, ""), "new": new.get(p, "")} for p in {**old, **new}]
    return sorted((r["from"]["qualname"], f'{r["to"]["file"]}:{r["to"]["qualname"]}', r["status"])
                  for r in analyse_changes(files)["data_flow"])


_HELP = "def helper(x):\n    return x\n"


@pytest.mark.parametrize("name, text", [
    ("pkg/use.py", "from pkg.lib import helper as h\ndef go():\n    return h(1)\n"),
    ("pkg/use.py", "from .lib import helper\nasync def go():\n    await helper(1)\n"),
    ("pkg/sub/use.py", "from ..lib import helper\ndef go():\n    return helper(1)\n"),
    ("pkg/use.py", "from . import lib\ndef go():\n    return lib.helper(1)\n"),
    ("use.py", "import pkg.lib\ndef go():\n    return pkg.lib.helper(1)\n"),
    ("use.py", "import pkg.lib as pl\ndef go():\n    return [pl.helper(x) for x in (1, 2)]\n"),
    ("use.py", "def go():\n    from pkg.lib import helper\n    return helper(1)\n"),
    ("pkg/use.py", "import lib\ndef go():\n    return lib.helper(1)\n"),
])
def test_a_call_through_an_import_reaches_the_changed_function(name, text):
    assert _flow({}, {"pkg/lib.py": _HELP, name: text}) == [("go", "pkg/lib.py:helper", "added")]


@pytest.mark.parametrize("text", [
    "def go(helper):\n    return helper(1)\n",                          # a parameter hides it
    "def go():\n    helper = print\n    return helper(1)\n",             # a local value hides it
    "def go(thing):\n    return thing.helper(1)\n",                     # a method of a value passed in
    "from json import helper\ndef go():\n    return helper(1)\n",       # an import of the same name
    "class C:\n    def helper(self):\n        return 1\ndef go():\n    return 'helper(1)'\n",
    # a base class that is not in the diff may have the method first
    "from ext import U\nclass K:\n    def m(self):\n        pass\nclass C(U, K):\n    def go(self):\n        self.m()\n",
    "class K:\n    def m(self):\n        pass\nclass N:\n    m = print\nclass C(N, K):\n    def go(self):\n        self.m()\n",
    # these run where `go` is defined, not when it is called
    "@helper(3)\ndef go():\n    return 1\n",
    "def go(x=helper(3)) -> helper(4):\n    return x\n",
])
def test_a_call_the_text_does_not_settle_is_left_out(text):
    assert _flow({}, {"pkg/lib.py": _HELP + text}) == []


def test_what_runs_when_a_nested_function_is_defined_is_a_call_of_the_one_around_it():
    text = "def outer():\n    @helper(3)\n    def go(helper=1):\n        return helper\n    return go\n"
    assert _flow({}, {"m.py": _HELP + text}) == [("outer", "m.py:helper", "added")]


@pytest.mark.timeout(20)
@pytest.mark.parametrize("bases", ["C.D", ", ".join(["C"] * 40)], ids=["its own member", "itself many times"])
def test_a_class_that_is_its_own_base_does_not_stop_the_review(bases):
    text = f"class C({bases}):\n    def go(self):\n        self.gone()\n        return C()\n"
    assert _flow({}, {"m.py": text}) == [("C.go", "m.py:C", "added")]


def test_calls_between_methods_follow_self_super_and_a_new_object():
    text = """class Base:
    def save(self):
        return self.check()

    def check(self):
        return True


class Child(Base):
    def __init__(self):
        self.ready = self.check()

    def save(self):
        return super().save()


def main():
    return Child().save()
"""
    assert _flow({}, {"m.py": text}) == [
        ("Base.save", "m.py:Base.check", "added"),
        ("Child.__init__", "m.py:Base.check", "added"),
        ("Child.save", "m.py:Base.save", "added"),
        ("main", "m.py:Child.__init__", "added"),
        ("main", "m.py:Child.save", "added"),
    ]


def test_a_renamed_file_keeps_its_calls_and_names_only_what_changed():
    from agents.core.codeintel import analyse_changes

    old = "def a():\n    return b()\n\n\ndef b():\n    return 1\n\n\ndef same():\n    return 0\n"
    new = old.replace("return b()", "return -b()").replace("return 1", "return 2")
    found = analyse_changes([{"path": "new.py", "old_path": "old.py", "old": old, "new": new},
                             {"path": "old.py", "old_path": "old.py", "old": "", "new": _HELP}])
    assert [(r["qualname"], r["status"]) for r in found["files"]["new.py"]["functions"]] == [
        ("a", "modified"), ("b", "modified")]
    assert [(r["from"]["qualname"], r["to"], r["status"]) for r in found["data_flow"]] == [
        ("a", {"file": "new.py", "qualname": "b"}, "unchanged")]


@pytest.mark.parametrize("old, new, expected", [
    # a change inside a method is the method's; the class keeps its own lines
    ("class C:\n    x = 1\n\n    def m(self):\n        return 1\n",
     "class C:\n    x = 1\n\n    def m(self):\n        return 2\n", [("C.m", "modified")]),
    ("class C:\n    x = 1\n\n    def m(self):\n        return 1\n",
     "class C:\n    x = 2\n\n    def m(self):\n        return 1\n", [("C", "modified")]),
    ("class C:\n    x = 1\n\n    def m(self):\n        return 1\n", "class C:\n    x = 1\n", [("C.m", "removed")]),
    # a decorator and a last comment belong to the function
    ("def f():\n    return 1\n", "@cached\ndef f():\n    return 1\n", [("f", "modified")]),
    ("def f():\n    return 1\n", "def f():\n    return 1\n    # done\n\n\n# apart\n", [("f", "modified")]),
    # a property and its setter share a name
    ("class C:\n    @property\n    def p(self):\n        return 1\n\n    @p.setter\n    def p(self, v):\n        pass\n",
     "class C:\n    @property\n    def p(self):\n        return 1\n\n    @p.setter\n    def p(self, v):\n        v()\n",
     [("C.p", "modified")]),
    ("def a():\n    return 1\n\n\ndef b():\n    return 2\n", "def b():\n    return 2\n\n\ndef a():\n    return 1\n", []),
    # the first method of a class, or the last nested function, leaves the lines around it as they were
    ("class C:\n    x = 1\n\n    y = 2\n", "class C:\n    x = 1\n\n    y = 2\n\n    def m(self):\n        return 1\n",
     [("C.m", "added")]),
    ("def f():\n    a = 1\n\n    def g():\n        pass\n\n    b = 2\n\n    return b\n",
     "def f():\n    a = 1\n\n    b = 2\n\n    return b\n", [("f.g", "removed")]),
    # a blank line inside a text is part of what the function says
    ('def f():\n    s = """a\n\nb"""\n\n    def g():\n        return s\n',
     'def f():\n    s = """a\nb"""\n\n    def g():\n        return s\n', [("f", "modified")]),
    ("match 1:\n    case 1:\n        def f():\n            return 1\n",
     "match 1:\n    case 1:\n        def f():\n            return 2\n", [("f", "modified")]),
])
def test_a_changed_line_belongs_to_the_innermost_function_or_class(old, new, expected):
    from agents.core.codeintel import analyse_changes

    report = analyse_changes([{"path": "m.py", "old_path": "m.py", "old": old, "new": new}])["files"]["m.py"]
    assert [(r["qualname"], r["status"]) for r in report["functions"]] == expected


@pytest.mark.parametrize("source, reason", [
    ("X = 1\n" * 200_000, "too_large"), ("def f(:\n", "syntax_error"), ("(" * 5000 + ")" * 5000, None),
    ("x = 1" + "+1" * 100_000, None)], ids=["large", "broken", "nested", "long"])
def test_a_file_too_large_or_too_deep_to_read_is_reported_and_does_not_stop_the_others(source, reason):
    from agents.core.codeintel import analyse_changes

    found = analyse_changes([{"path": "a.py", "old_path": "a.py", "old": "", "new": source},
                             {"path": "b.py", "old_path": "b.py", "old": "", "new": _HELP}])["files"]
    unread = found["a.py"]["unread"]
    assert reason is None or unread["reason"] == reason
    assert found["b.py"]["functions"][0]["qualname"] == "helper"


@pytest.mark.timeout(30)
def test_many_changed_files_or_one_name_defined_many_times_are_read_in_seconds():
    from agents.core.codeintel import analyse_changes

    calls = "from absent import gone\ndef go():\n" + "    gone(1)\n" * 50
    files = [{"path": f"a/b/c/m{n}.py", "old_path": f"a/b/c/m{n}.py", "old": "", "new": calls} for n in range(800)]
    same = "def g():\n    return 1\n" * 20_000
    files.append({"path": "g.py", "old_path": "g.py", "old": same, "new": same.replace("1", "2")})
    found = analyse_changes(files)
    assert found["data_flow"] == [] and len(found["files"]["g.py"]["functions"]) == 20_000
