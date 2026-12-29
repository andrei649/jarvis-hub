"""changes.py — which functions a diff changed, and which of them call each other.

Works on the text of the two versions of each changed Python file, never on the files
themselves, so it reads nothing the diff does not already show. A function or class is
listed when its OWN text differs: a change inside a method lists the method and not its
class, and a function that only moved is not listed. (The ``+``/``-`` lines alone cannot
tell: git may draw a new function through the last lines of the unchanged one above it.)

Calls are read from the text too. A call whose target the text does not settle (a method of
a value that was passed in, a name that a parameter hides, a module that is not in the diff)
is left out rather than guessed.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field

from .index import walk_symbols

PYTHON_SUFFIXES = (".py", ".pyi", ".pyw")
#: One file above this is not parsed: ``ast.parse`` holds the interpreter while it runs.
MAX_SOURCE_CHARS = 1_000_000
MAX_PASSED_CHARS = 80

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.ClassDef)
_UNKNOWN = ("unknown",)     # the name is bound, to something the text does not settle


@dataclass(eq=False)
class _Symbol:
    node: ast.AST
    qualname: str
    kind: str
    line: int
    end: int
    text: list[str] = field(default_factory=list)
    #: `text` without the blank lines that only separate code
    code: list[str] = field(default_factory=list)


@dataclass
class _Module:
    path: str       # where this version of the file is: imports are resolved against it
    key: str        # the file's name in the diff, the same for both versions of a renamed file
    symbols: list[_Symbol]
    text: list[str]  # the lines outside every function and class
    #: scope qualname ("" for the module) -> name -> what it is bound to
    names: dict[str, dict[str, tuple]] = field(default_factory=dict)
    by_name: dict[str, _Symbol] = field(default_factory=dict)


# ── one version of one file ──────────────────────────────────────────────────

def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _last_line(node: ast.AST, lines: list[str]) -> int:
    """The end of *node*, with the comments that follow its last statement inside its block."""
    end = node.end_lineno
    for number in range(end + 1, len(lines) + 1):
        line = lines[number - 1]
        if not line.strip():
            continue
        if not line.lstrip().startswith("#") or _indent(line) <= node.col_offset:
            break
        end = number
    return end


def _parameters(function: ast.AST) -> list[ast.arg]:
    args = function.args
    return [a for a in (*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg) if a]


def _header(scope: ast.AST) -> list[ast.AST]:
    """What runs where a function or class is defined, not when it is called."""
    if isinstance(scope, ast.ClassDef):
        return [*scope.decorator_list, *scope.bases, *scope.keywords]
    parts = (*scope.decorator_list, *scope.args.defaults, *scope.args.kw_defaults,
             *(a.annotation for a in _parameters(scope)), scope.returns)
    return [part for part in parts if part]


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """Every node that runs in *scope*: of a function or class nested in it, only the header."""
    if isinstance(scope, _FUNCTIONS):
        yield from _parameters(scope)
    waiting = scope.body[::-1]
    while waiting:
        node = waiting.pop()
        yield node
        inner = _header(node) if isinstance(node, _SCOPES) else list(ast.iter_child_nodes(node))
        waiting.extend(inner[::-1])


def _bound_names(scope: ast.AST, qualname: str, kind: str) -> dict[str, tuple]:
    names: dict[str, tuple] = {}
    for node in _own_nodes(scope):
        if isinstance(node, ast.arg):
            names[node.arg] = ("other",)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.setdefault(node.id, ("other",))
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.setdefault(node.name, ("other",))
        elif isinstance(node, ast.Import):
            for item in node.names:
                bound = item.asname or item.name.partition(".")[0]
                names[bound] = ("import", 0, item.name if item.asname else bound, None)
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                names[item.asname or item.name] = ("import", node.level, node.module or "", item.name)
    if kind == "method":
        static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in scope.decorator_list)
        first = (scope.args.posonlyargs + scope.args.args)[:1]
        if first and not static:
            names[first[0].arg] = ("instance", qualname.rpartition(".")[0])
    for node in _own_nodes(scope):
        if isinstance(node, _SCOPES):
            # Imported and defined (`try: import ... except ImportError: def ...`): either may run.
            both = names.get(node.name, ("",))[0] == "import"
            names[node.name] = ("other",) if both else (
                "symbol", f"{qualname}.{node.name}" if qualname else node.name)
    return names


def _read_module(source: str, path: str, key: str) -> _Module:
    lines = source.split("\n")
    tree = ast.parse(source)
    symbols: list[_Symbol] = []
    owner: list[_Symbol | None] = [None] * (len(lines) + 1)
    names = {"": _bound_names(tree, "", "module")}
    for node, qualname, kind in walk_symbols(tree):
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        symbol = _Symbol(node, qualname, kind, node.lineno, _last_line(node, lines))
        symbols.append(symbol)
        # Outer symbols come first, so each line ends up with the innermost one around it.
        owner[first:symbol.end + 1] = [symbol] * (symbol.end + 1 - first)
        names[qualname] = _bound_names(node, qualname, kind)
    quoted: set[int] = set()    # lines that start inside a string
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and node.end_lineno > node.lineno:
            quoted.update(range(node.lineno + 1, node.end_lineno + 1))
    outside = _Symbol(tree, "", "module", 1, len(lines))
    for number, line in enumerate(lines, 1):
        holder = owner[number] or outside
        holder.text.append(line)
        if line.strip() or number in quoted:
            holder.code.append(line)
    return _Module(path, key, symbols, outside.code, names, {s.qualname: s for s in symbols})


def _parse(source: str, path: str, key: str, side: str) -> _Module | dict:
    """The parsed version, or why it could not be read."""
    if len(source) > MAX_SOURCE_CHARS:
        return {"reason": "too_large", "side": side, "line": None}
    try:
        return _read_module(source.lstrip("\ufeff"), path, key)
    except SyntaxError as exc:
        return {"reason": "syntax_error", "side": side, "line": exc.lineno}
    except (ValueError, RecursionError, MemoryError):
        return {"reason": "unreadable", "side": side, "line": None}


# ── what changed ─────────────────────────────────────────────────────────────

def _row(status: str, old: _Symbol | None, new: _Symbol | None) -> dict:
    shown = new or old
    return {"qualname": shown.qualname, "kind": shown.kind, "status": status,
            "old_line": old.line if old else None, "new_line": new.line if new else None}


def _changed_symbols(old: _Module, new: _Module) -> list[dict]:
    rows = []
    named: dict[str, tuple[list[_Symbol], list[_Symbol]]] = {}
    for side, module in enumerate((old, new)):
        for symbol in module.symbols:
            named.setdefault(symbol.qualname, ([], []))[side].append(symbol)
    # The blank lines around a nested function belong to nobody: putting one in or taking it
    # out must not list what is around it.
    holders = {name.rpartition(".")[0] for name in named}
    for name, (before, after) in named.items():
        own = "code" if name in holders else "text"
        # One name can be defined twice (a property and its setter): the equal ones cancel out.
        equal: dict[tuple[str, ...], list[_Symbol]] = {}
        for symbol in before:
            equal.setdefault(tuple(getattr(symbol, own)), []).append(symbol)
        unmatched = []
        for symbol in after:
            twins = equal.get(tuple(getattr(symbol, own)))
            if twins:
                twins.pop(0)
            else:
                unmatched.append(symbol)
        left = {id(symbol) for twins in equal.values() for symbol in twins}
        before, after = [symbol for symbol in before if id(symbol) in left], unmatched
        for index in range(max(len(before), len(after))):
            was = before[index] if index < len(before) else None
            now = after[index] if index < len(after) else None
            rows.append(_row("modified" if was and now else "added" if now else "removed", was, now))
    return sorted(rows, key=lambda row: (row["new_line"] or row["old_line"], row["qualname"]))


# ── which changed functions call each other ──────────────────────────────────

class _Version:
    """All changed files as they are on one side of the diff."""

    def __init__(self, modules: list[_Module]) -> None:
        self.files = {module.path: module for module in modules}
        self._imports: dict[tuple[str, int, str], tuple | None] = {}
        self._from_bases: dict[tuple[str, str, str], tuple | None] = {}

    def _file(self, base: str) -> _Module | None:
        for suffix in PYTHON_SUFFIXES:
            found = self.files.get(base + suffix) or self.files.get(f"{base}/__init__{suffix}".lstrip("/"))
            if found:
                return found
        return None

    def _import(self, module: _Module, level: int, dotted: str) -> tuple | None:
        folders = module.path.split("/")[:-1]
        parts = [part for part in dotted.split(".") if part]
        if level:
            if level - 1 > len(folders):
                return None
            return ("module", "/".join(folders[:len(folders) - level + 1] + parts))
        if parts[0] in sys.stdlib_module_names:
            return None
        # The import root is the repository, `src`, or a folder above the importing file.
        for root in ([], ["src"], *(folders[:n] for n in range(len(folders), 0, -1))):
            base = "/".join([*root, *parts])
            if self._file(base) or any(path.startswith(base + "/") for path in self.files):
                return ("module", base)
        return None

    def _bound(self, module: _Module, binding: tuple, depth: int) -> tuple | None:
        if binding[0] in ("symbol", "instance"):
            return (binding[0], module, binding[1])
        if binding[0] == "import":
            _, level, dotted, name = binding
            key = (module.path, level, dotted)
            if key not in self._imports:
                self._imports[key] = self._import(module, level, dotted)
            found = self._imports[key]
            return self._member(found, name, depth + 1) if found and name else found
        return None

    def _member(self, thing: tuple | None, name: str, depth: int = 0) -> tuple | None:
        if thing is None or thing == _UNKNOWN or depth > 8:     # imports and base classes can go round in a circle
            return None
        if thing[0] == "module":
            module = self._file(thing[1])
            binding = module.names[""].get(name) if module else None
            return self._bound(module, binding, depth) if binding else ("module", f"{thing[1]}/{name}".lstrip("/"))
        _, module, qualname = thing
        symbol = module.by_name.get(qualname)
        if symbol is None or not isinstance(symbol.node, ast.ClassDef):
            return None
        if name in module.names[qualname]:
            own = module.names[qualname][name]
            return ("symbol", module, own[1]) if own[0] == "symbol" else _UNKNOWN
        return self._inherited(module, symbol, name, depth)

    def _inherited(self, module: _Module, symbol: _Symbol, name: str, depth: int) -> tuple | None:
        key = (module.path, symbol.qualname, name)
        if key not in self._from_bases:
            self._from_bases[key] = _UNKNOWN    # what a class that is its own base finds here
            around = symbol.qualname.rpartition(".")[0]
            found = None
            for base in symbol.node.bases:
                above = self._thing(module, around, base)
                # A base whose text is not here may have the name before the next base does.
                found = self._member(above, name, depth + 1) if self._is_class(above) else _UNKNOWN
                if found:
                    break
            self._from_bases[key] = found
        return self._from_bases[key]

    @staticmethod
    def _is_class(thing: tuple | None) -> bool:
        return bool(thing) and thing[0] == "symbol" and isinstance(thing[1].by_name[thing[2]].node, ast.ClassDef)

    def _name(self, module: _Module, scope: str, name: str) -> tuple | None:
        start = scope
        while True:
            node = module.by_name.get(scope)
            # A class body's names are not visible from the functions inside it.
            if scope == start or not (node and isinstance(node.node, ast.ClassDef)):
                binding = module.names[scope].get(name)
                if binding:
                    return self._bound(module, binding, 0)
            if not scope:
                return None
            scope = scope.rpartition(".")[0]

    def _thing(self, module: _Module, scope: str, node: ast.AST) -> tuple | None:
        """The module, function, class or instance the expression *node* names, if the text settles it."""
        if isinstance(node, ast.Name):
            return self._name(module, scope, node.id)
        if isinstance(node, ast.Attribute):
            inner = node.value
            if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == "super":
                owner = module.by_name.get(scope.rpartition(".")[0])
                if owner and isinstance(owner.node, ast.ClassDef):
                    return self._inherited(module, owner, node.attr, 0)
                return None
            return self._member(self._thing(module, scope, inner), node.attr)
        if isinstance(node, ast.Call):
            made = self._thing(module, scope, node.func)
            if self._is_class(made):
                return ("instance", made[1], made[2])
        return None

    def calls(self, changed: set[tuple[str, str]]) -> dict[tuple, list[dict]]:
        """(caller, callee) -> its calls, where both ends are in *changed*."""
        found: dict[tuple, list[dict]] = {}
        for module in self.files.values():
            for symbol in module.symbols:
                caller = (module.key, symbol.qualname)
                if caller not in changed:
                    continue
                own = list(_own_nodes(symbol.node))
                alone = [node.value for node in own if isinstance(node, ast.Expr)]
                dropped = {id(node.value if isinstance(node, ast.Await) else node) for node in alone}
                for node in own:
                    if not isinstance(node, ast.Call):
                        continue
                    try:
                        target = self._thing(module, symbol.qualname, node.func)
                        made = self._member(target, "__init__") if self._is_class(target) else None
                    except RecursionError:
                        continue
                    if target is None or target[0] != "symbol":
                        continue
                    callee = (target[1].key, target[2])
                    if made and made[0] == "symbol" and (made[1].key, made[2]) in changed:
                        callee = (made[1].key, made[2])
                    if callee in changed:
                        found.setdefault((caller, callee), []).append(
                            {"line": node.lineno, "passes": _passed(node),
                             "result_used": id(node) not in dropped})
        for rows in found.values():
            rows.sort(key=lambda row: row["line"])
        return found


def _passed(call: ast.Call) -> list[str]:
    """The arguments as they are written, each cut to a line's length and marked when cut."""
    texts = []
    for arg in (*call.args, *call.keywords):
        try:
            text = ast.unparse(arg)
        except RecursionError:
            text = "…"
        texts.append(text if len(text) <= MAX_PASSED_CHARS else text[:MAX_PASSED_CHARS] + "…")
    return texts


def _data_flow(old: _Version, new: _Version, changed: set[tuple[str, str]]) -> list[dict]:
    before, after = old.calls(changed), new.calls(changed)
    rows = []
    for edge in dict.fromkeys((*after, *before)):
        was, now = before.get(edge), after.get(edge)
        if was and now:
            same = [{**c, "line": 0} for c in was] == [{**c, "line": 0} for c in now]
            status = "unchanged" if same else "modified"
        else:
            status = "added" if now else "removed"
        (from_file, from_name), (to_file, to_name) = edge
        rows.append({"from": {"file": from_file, "qualname": from_name},
                     "to": {"file": to_file, "qualname": to_name},
                     "status": status, "calls": now or was})
    return rows


def analyse_changes(files: list[dict]) -> dict:
    """What changed in *files*, each ``{"path", "old_path", "old", "new"}`` with both full texts
    ("" where the file did not exist).

    Returns ``{"files": {path: {"functions", "outside_changed", "unread"}}, "data_flow": [...]}``.
    """
    reports: dict[str, dict] = {}
    old_modules, new_modules, changed = [], [], set()
    for item in files:
        path = item["path"]
        old = _parse(item["old"], item["old_path"], path, "old")
        new = _parse(item["new"], path, path, "new")
        unread = next((side for side in (new, old) if isinstance(side, dict)), None)
        if unread:
            reports[path] = {"functions": [], "outside_changed": False, "unread": unread}
            continue
        rows = _changed_symbols(old, new)
        reports[path] = {"functions": rows, "outside_changed": old.text != new.text, "unread": None}
        changed.update((path, row["qualname"]) for row in rows)
        # A side on which the file does not exist holds no name: `a.py` renamed to `b.py` beside
        # a new `a.py` is two files that both say they were `a.py`.
        if item["old"]:
            old_modules.append(old)
        if item["new"]:
            new_modules.append(new)
    return {"files": reports, "data_flow": _data_flow(_Version(old_modules), _Version(new_modules), changed)}
