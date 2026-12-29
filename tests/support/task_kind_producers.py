"""Where the program names an action kind, read from its source.

Three scans, each a tuple of :class:`Site`:

* :func:`task_kind_sites`: every call that proposes a task for the autonomy queue;
* :func:`action_kind_sites`: every ``Action`` built for the Action Kernel;
* :func:`handler_kind_sites`: every kind (or beginning of one) an executor handler is
  registered for, because a card of that kind can be posted without any producer here.

A call whose kind is only known at run time comes back with ``kinds=None``, so the caller has
to account for it by name (``tests/support/action_kind_accounts.py``).

What counts as a proposal: a call of one of the intake names below, or of a name the program
binds one of them to (``put = worker.govern_enqueue``, ``Thing(propose=worker.govern_enqueue)``),
a call that hands one of them its arguments (``asyncio.to_thread(irreversible.enqueue, orch,
KIND, ...)``), ``submit`` with an agent, a kind and a title, a call of any name with the shape
of a proposal (``autonomy_level=``, or ``kind``, ``title`` and ``payload`` together), and a
gated ToolRPC tool registered without an intake of its own, because calling it proposes
``toolrpc.<name>``. What counts as an ``Action`` is any use of the kernel's class that is not a
type: a call, and a class handed on (``partial(Action, ...)``), which is a run-time site.

How a kind is worked out: a literal, a constant of this or another module or class, a choice or
a joined text of those, a local name every assignment of which is one of those, and a parameter
of a function whose callers all pass one of those (then each caller is its own site). A caller
is found under an imported name, and where the function is handed to ``to_thread`` or ``partial``
with its arguments; a function handed on in any other way is a run-time site.

Not seen: a table row written by hand; a proposal built from a stored partial, or through an
intake that was handed over by position to a parameter that is not named after one; an
``Action`` whose kind is changed after it was built; and a handler registered on a variable
whose name does not contain ``executor``.
"""

from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Where the program's own code is; ``apps/`` runs on its own and never loads the hub.
PROGRAM = ("agents", "scripts")
#: The intake itself: it passes on the kind it was given (a literal kind there still counts).
PLUMBING = ("agents/core/autonomy/queue.py", "agents/core/autonomy/worker.py",
            "agents/core/kernel/binding.py")
INTAKES = frozenset({"enqueue", "_enqueue", "govern_enqueue", "_governed_enqueue", "enqueue_mediated"})
#: Functions that answer with one of the intakes.
INTAKE_FACTORIES = frozenset({"task_intake", "_governed_intake"})
#: Not this hub's queue: vendored programs, and checks that fill a throwaway queue of their own.
SKIPPED = ("agents/vendor/", "agents/core/observability/reality_harness.py",
           "agents/core/observability/media_reality.py")
KERNEL = "agents.core.kernel"
_NAMES_INTAKE = re.compile(r"enqueue|task_intake")
#: The class, not the many mentions of the "Action Kernel".
_NAMES_ACTION = re.compile(r"\bAction\b(?! Kernel)")

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_SCOPES = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class Site:
    where: str                       # "agents/core/x.py::Class.method"
    line: int
    kinds: frozenset[str] | None     # None: decided at run time
    asked: str = ""                  # the expression that decides it

    @property
    def key(self) -> str:
        """The name of this site in the accounts: no line, so an edit above it changes nothing."""
        return f"{self.where} [{self.asked}]"


class _Unknown(Exception):
    pass


def _last_name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _own_nodes(function: ast.AST) -> Iterator[ast.AST]:
    """The nodes of *function* without those of the functions and classes inside it."""
    todo = list(ast.iter_child_nodes(function))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            todo.extend(ast.iter_child_nodes(node))


def _with_scope(tree: ast.AST) -> Iterator[tuple[ast.AST, list[ast.AST]]]:
    """Every node, with the classes and functions around it, outermost first."""
    todo: list[tuple[ast.AST, list[ast.AST]]] = [(tree, [])]
    while todo:
        node, scope = todo.pop()
        inner = [*scope, node] if isinstance(node, _SCOPES) else scope
        for child in ast.iter_child_nodes(node):
            yield child, inner
            todo.append((child, inner))


def _parameters(function: ast.AST) -> list[ast.arg]:
    args = function.args
    return [*args.posonlyargs, *args.args, *args.kwonlyargs]


class _Module:
    def __init__(self, path: Path) -> None:
        self.path = path.relative_to(ROOT).as_posix()
        self.source = path.read_text(encoding="utf-8")
        self.tree = ast.parse(self.source)
        parts = list(path.relative_to(ROOT).with_suffix("").parts)
        self.name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        self.package = self.name if parts[-1] == "__init__" else self.name.rpartition(".")[0]
        self.scoped = list(_with_scope(self.tree))
        self.nodes = [node for node, _scope in self.scoped]
        self.calls = [(node, scope) for node, scope in self.scoped if isinstance(node, ast.Call)]

    def _source_of(self, node: ast.ImportFrom) -> str:
        return importlib.util.resolve_name("." * node.level + (node.module or ""), self.package)

    def _load(self, name: str):
        try:
            return importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 — a module that cannot be read here names no kind
            raise _Unknown from exc

    def _imported(self, name: str, nodes: Iterable[ast.AST]):
        """What an ``import`` among *nodes* binds *name* to."""
        for node in nodes:
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                if (alias.asname or alias.name) != name:
                    continue
                source = self._load(self._source_of(node))
                if not hasattr(source, alias.name):
                    return self._load(f"{source.__name__}.{alias.name}")
                return getattr(source, alias.name)
        raise _Unknown

    def _binder(self, name: str, scope: list[ast.AST]) -> ast.AST | None:
        """The innermost function around the call that binds *name* itself."""
        for item in reversed(scope):
            if isinstance(item, ast.ClassDef):
                continue
            args = item.args
            named = {arg.arg for arg in (*_parameters(item), args.vararg, args.kwarg) if arg}
            named |= {node.id for node in _own_nodes(item)
                      if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
            if name in named:
                return item
        return None

    def value(self, node: ast.AST, scope: list[ast.AST]):
        if isinstance(node, ast.Name):
            if self._binder(node.id, scope) is not None:
                raise _Unknown
            for item in reversed(scope):        # two functions can import two things as ``KIND``
                own = [] if isinstance(item, ast.ClassDef) else [
                    part for part in _own_nodes(item) if isinstance(part, ast.ImportFrom)
                    and node.id in {alias.asname or alias.name for alias in part.names}]
                if own:
                    return self._imported(node.id, own)
            module = self._load(self.name)
            return getattr(module, node.id) if hasattr(module, node.id) else self._imported(node.id, self.nodes)
        if isinstance(node, ast.Attribute):
            if _last_name(node.value) in {"self", "cls"}:
                owner = next((item for item in reversed(scope) if isinstance(item, ast.ClassDef)), None)
                held = getattr(self._load(self.name), owner.name, None) if owner else None
            else:
                held = self.value(node.value, scope)
            if not hasattr(held, node.attr):
                raise _Unknown
            return getattr(held, node.attr)
        raise _Unknown

    def _loop(self, node: ast.Name, function: ast.AST) -> list[tuple[str, ast.AST]]:
        """The ``for`` around *node* that alone gives it its value there, if there is one: a
        function can use one name for several loops."""
        inner = None
        for loop in _own_nodes(function):
            if isinstance(loop, ast.For | ast.AsyncFor) and isinstance(loop.target, ast.Name) \
                    and loop.target.id == node.id:
                body = [item for part in loop.body for item in ast.walk(part)]
                if any(item is node for item in body):
                    set_again = any(isinstance(item, ast.Name) and item.id == node.id
                                    and isinstance(item.ctx, ast.Store) for item in body)
                    inner = None if set_again else loop
        return [("each of", inner.iter)] if inner is not None else []

    def _assigned(self, name: str, function: ast.AST) -> Iterator[tuple[str, ast.AST]]:
        """Each expression *function* binds *name* to: ``("is", x)`` or ``("each of", xs)``."""
        def bind(target, value):
            if isinstance(target, ast.Name):
                if target.id == name:
                    yield "is", value
            elif isinstance(target, ast.Tuple | ast.List):
                same = isinstance(value, ast.Tuple | ast.List) and len(value.elts) == len(target.elts)
                if same and not any(isinstance(item, ast.Starred) for item in target.elts):
                    for one, held in zip(target.elts, value.elts, strict=True):
                        yield from bind(one, held)
                elif any(isinstance(item, ast.Name) and item.id == name for item in ast.walk(target)):
                    raise _Unknown

        found = 0
        for node in _own_nodes(function):
            pairs = ()
            if isinstance(node, ast.Assign):
                pairs = [pair for target in node.targets for pair in bind(target, node.value)]
            elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
                pairs = list(bind(node.target, node.value))
            elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension) and \
                    isinstance(node.target, ast.Name) and node.target.id == name:
                pairs = [("each of", node.iter)]
            found += len(pairs)
            yield from pairs
        stored = sum(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == name
                     for node in _own_nodes(function))
        if stored > found:           # a ``with``, an ``except``, a ``for a, b in``, ``+=``
            raise _Unknown

    def texts(self, node: ast.AST | None, scope: list[ast.AST], seen: frozenset = frozenset()) -> frozenset[str]:
        """Every text *node* can be; :class:`_Unknown` when that is not known from the source."""
        def every(nodes: Iterable[ast.AST]) -> frozenset[str]:
            return frozenset().union(*[self.texts(item, scope, seen) for item in nodes])

        if node is None:
            raise _Unknown
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return frozenset({node.value})
        if isinstance(node, ast.IfExp):
            return every((node.body, node.orelse))
        if isinstance(node, ast.BoolOp):
            return every(node.values)
        if isinstance(node, ast.JoinedStr | ast.BinOp):
            if isinstance(node, ast.BinOp) and not isinstance(node.op, ast.Add):
                raise _Unknown
            parts = node.values if isinstance(node, ast.JoinedStr) else [node.left, node.right]
            joined = frozenset({""})
            for part in parts:
                if isinstance(part, ast.FormattedValue):
                    if part.conversion != -1 or part.format_spec is not None:
                        raise _Unknown
                    part = part.value
                ends = self.texts(part, scope, seen)
                joined = frozenset(start + end for start in joined for end in ends)
            return joined
        if isinstance(node, ast.Name):
            binder = self._binder(node.id, scope)
            if binder is not None:
                if node.id in {arg.arg for arg in _parameters(binder)} or (binder, node.id) in seen:
                    raise _Unknown
                inside = scope[:scope.index(binder) + 1]
                known: frozenset[str] = frozenset()
                for how, value in self._loop(node, binder) or self._assigned(node.id, binder):
                    reader = self.texts if how == "is" else self._members
                    known |= reader(value, inside, seen | {(binder, node.id)})
                return known
        value = self.value(node, scope)
        if not isinstance(value, str):
            raise _Unknown
        return frozenset({value + ""})

    def _members(self, node: ast.AST, scope: list[ast.AST], seen: frozenset) -> frozenset[str]:
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            return frozenset().union(*[self.texts(item, scope, seen) for item in node.elts])
        if isinstance(node, ast.Call) and not node.args and not node.keywords:
            from agents.core.autonomy import irreversible

            value = self.value(node.func, scope)
            value = value() if value is irreversible.kinds else None
        else:
            value = self.value(node, scope)
        if not isinstance(value, tuple | list | set | frozenset | dict) or \
                not all(isinstance(item, str) for item in value):
            raise _Unknown
        return frozenset(value)

    def intake_names(self) -> tuple[frozenset[str], frozenset[str]]:
        """The names this file binds an intake to, and the keywords it hands one over as."""
        bound, handed = set(), set()
        for node in self.nodes:
            if isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr) and _is_intake(node.value, INTAKES):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                bound |= {_last_name(target) for target in targets} - {""}
            elif isinstance(node, ast.ImportFrom):
                bound |= {alias.asname for alias in node.names if alias.asname and alias.name in INTAKES}
            elif isinstance(node, ast.Call):
                handed |= {keyword.arg.lstrip("_") for keyword in node.keywords
                           if keyword.arg and _is_intake(keyword.value, INTAKES)}
        return frozenset(bound), frozenset(handed)


def _is_intake(node: ast.AST | None, names: frozenset[str]) -> bool:
    """Is *node* (not called) one of the intakes, or a choice that can be one?"""
    if isinstance(node, ast.BoolOp):
        return any(_is_intake(item, names) for item in node.values)
    if isinstance(node, ast.IfExp):
        return _is_intake(node.body, names) or _is_intake(node.orelse, names)
    if isinstance(node, ast.Call):
        name = _last_name(node.func)
        if name == "getattr":
            return len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and node.args[1].value in names
        return name in INTAKE_FACTORIES or name == "partial" and bool(node.args) and _is_intake(node.args[0], names)
    return _last_name(node) in names


def _submits_a_task(call: ast.Call) -> bool:
    """``worker.submit(agent, kind, title, ...)``, each by position or by name; a thread pool's
    ``submit(f, ...)`` is not one, nor is a call whose first argument is a record of its own."""
    receiver = _last_name(call.func.value).lower() if isinstance(call.func, ast.Attribute) else ""
    named = {keyword.arg for keyword in call.keywords}
    return (_last_name(call.func).lstrip("_") == "submit"
            and (len(call.args) >= 3 or None in named or "title" in named and ("kind" in named or len(call.args) == 2))
            and not (len(call.args) > 1 and isinstance(call.args[1], ast.Dict | ast.DictComp))
            and not any(word in receiver for word in ("pool", "executor")))


def _proposal(call: ast.Call, intakes: frozenset[str]) -> tuple[bool, ast.AST | None]:
    """``(is it a proposal, the expression of its kind)``."""
    name, args = _last_name(call.func), list(call.args)
    direct = _is_intake(call.func, intakes) or _submits_a_task(call)
    if not direct:
        for index, arg in enumerate(args):
            if _is_intake(arg, intakes) and len(args) > index + 1:
                direct, args = True, args[index + 1:]
                break
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    shaped = "autonomy_level" in named or {"kind", "title", "payload"} <= set(named)
    if not direct and (not shaped or name[:1].isupper() or name[:2].strip("_")[:1].isupper()):
        return False, None
    kind = named.get("kind") or (args[1] if len(args) > 1 else None)
    if kind is not None and _is_intake(kind, intakes):
        return False, None                      # a choice between intakes, not a call of one
    forwards = None in named or any(isinstance(arg, ast.Starred) for arg in args)
    # ``dispatch.enqueue(job_id)`` or a helper taking one payload: no kind, not a task.
    return kind is not None or forwards or shaped, kind


def _gated_tool(call: ast.Call) -> tuple[bool, ast.AST | None]:
    if _last_name(call.func) != "register_tool":
        return False, None
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    gated = named.get("gated")
    open_tool = gated is None and None not in named or isinstance(gated, ast.Constant) and gated.value is False
    if open_tool or "gated_intake" in named:
        return False, None
    return True, call.args[0] if call.args else named.get("name")


@functools.cache
def _module(path: Path, _root: Path) -> _Module:
    return _Module(path)


@functools.cache
def _files(_root: Path) -> tuple[tuple[Path, str], ...]:
    return tuple((path, path.read_text(encoding="utf-8"))
                 for folder in PROGRAM for path in sorted((ROOT / folder).rglob("*.py")))


def _calling(*names: str) -> Callable[[str], bool]:
    """Whether a source text can hold a call of one of *names*."""
    return lambda source: any(f"{name}(" in source for name in names)


def _modules(paths: tuple[Path, ...], worth: Callable[[str], object], skipped: tuple[str, ...]) -> Iterator[_Module]:
    """The files whose text is *worth* a look, parsed: of *paths*, or of the whole program."""
    files = [(path, path.read_text(encoding="utf-8")) for path in paths] or _files(ROOT)
    for path, source in files:
        if worth(source) and not path.relative_to(ROOT).as_posix().startswith(skipped):
            yield _module(path, ROOT)


def _where(module: _Module, scope: list[ast.AST]) -> str:
    return f"{module.path}::{'.'.join(item.name for item in scope) or '<module>'}"


def _argument(call: ast.Call, function: ast.AST, name: str, *, method: bool) -> ast.AST | None:
    """What *call* passes *function* as its parameter *name*: its default when it is left out,
    None when that cannot be told."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    args = function.args
    placed = [arg.arg for arg in (*args.posonlyargs, *args.args)][1 if method else 0:]
    if name in placed and placed.index(name) < len(call.args):
        before = call.args[:placed.index(name) + 1]
        return None if any(isinstance(arg, ast.Starred) for arg in before) else before[-1]
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(word.arg is None for word in call.keywords):
        return None
    defaults = dict(zip(reversed([arg.arg for arg in (*args.posonlyargs, *args.args)]),
                        reversed(args.defaults), strict=False))
    defaults |= {arg.arg: value for arg, value in zip(args.kwonlyargs, args.kw_defaults, strict=True) if value}
    return defaults.get(name)


def _callers(module: _Module, function: ast.AST, scope: list[ast.AST],
             paths: tuple[Path, ...]) -> list[tuple[_Module, ast.AST, list[ast.AST], bool]]:
    """Every use of *function* outside a type: of a function of the module, wherever it is imported,
    under any name; of a method or an inner function, in its own file, and of a method in the files
    of the classes made from its own. A call that is handed the function (``to_thread(ask, kernel,
    KIND)``) comes back as the call of it that it makes; any other use as the bare name. Empty when
    nothing calls it."""
    top = not scope
    method = bool(scope) and isinstance(scope[-1], ast.ClassDef)
    word = re.compile(rf"\b{re.escape(function.name)}\b")
    found = []
    for other in _modules(paths, word.search, ("agents/vendor/",)) if top or method else (module,):
        names, imported = {function.name}, set()
        if other is not module and method:
            if not any(isinstance(node, ast.ClassDef) and scope[-1].name in map(_last_name, node.bases)
                       for node in other.nodes):
                continue
        elif other is not module:
            imported = {alias.asname or alias.name for node in other.nodes if isinstance(node, ast.ImportFrom)
                        for alias in node.names if alias.name == function.name}
            names |= imported

        def is_it(node: ast.AST, inside: list[ast.AST], called: bool, other=other, names=names, imported=imported) -> bool:
            if _last_name(node) not in names or not isinstance(node.ctx, ast.Load):
                return False
            if method:
                return isinstance(node, ast.Attribute)
            if other is module:
                return called or isinstance(node, ast.Name)
            try:
                return getattr(other.value(node, inside), "__module__", None) == module.name
            except _Unknown:
                return called or _last_name(node) in imported     # cannot be told apart, so it counts

        used: set[int] = set()
        for call, inside in other.calls:
            if is_it(call.func, inside, True):
                used.add(id(call.func))
                found.append((other, call, inside, method))
            for index, arg in enumerate(call.args):
                if len(call.args) > index + 1 and is_it(arg, inside, False):
                    used.add(id(arg))
                    makes = ast.Call(arg, call.args[index + 1:], call.keywords)
                    found.append((other, ast.copy_location(makes, call), inside, method))
        found += [(other, node, inside, method) for node, inside in other.scoped
                  if id(node) not in used and is_it(node, inside, False)]
    return found if any(isinstance(use, ast.Call) for _other, use, _inside, _method in found) else []


def _resolve(module: _Module, node: ast.AST | None, scope: list[ast.AST], line: int, paths: tuple[Path, ...],
             seen: frozenset = frozenset()) -> list[Site]:
    """The site of a kind given as *node*, or, for a parameter, one site for each caller."""
    here = Site(_where(module, scope), line, None, "" if node is None else ast.unparse(node))
    if node is None:
        return [here]
    try:
        return [Site(here.where, line, module.texts(node, scope), here.asked)]
    except _Unknown:
        pass
    binder = module._binder(node.id, scope) if isinstance(node, ast.Name) else None
    if binder is None or node.id not in {arg.arg for arg in _parameters(binder)} or (binder, node.id) in seen:
        return [here]
    if any(isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store) and item.id == node.id
           for item in _own_nodes(binder)):
        return [here]                   # a parameter the function changes
    around = scope[:scope.index(binder)]
    # The callers of an intake are proposals themselves. A public method can be called on any
    # object, so its callers cannot be told: both are accounted for by name.
    if binder.name in INTAKES or around and not binder.name.startswith("_"):
        return [here]
    callers = _callers(module, binder, around, paths)
    if not callers:
        return [here]
    found = []
    for other, call, inside, method in callers:
        if not isinstance(call, ast.Call):
            found.append(Site(_where(other, inside), call.lineno, None, f"{binder.name} handed on"))
            continue
        passed = _argument(call, binder, node.id, method=method)
        found += _resolve(other, passed, inside, call.lineno, paths, seen | {(binder, node.id)})
    return found


@functools.cache
def task_kind_sites(*paths: Path) -> tuple[Site, ...]:
    """Every proposal in *paths*, or in the whole program."""
    handed = frozenset().union(*[module.intake_names()[1] for module in _modules(
        paths, _NAMES_INTAKE.search, SKIPPED)])
    everywhere = INTAKES | handed | {f"_{name}" for name in handed}
    calls_one = _calling("submit", "register_tool", *handed)

    def worth(source: str) -> bool:
        return (_NAMES_INTAKE.search(source) is not None or "autonomy_level" in source or calls_one(source)
                or all(word in source for word in ("payload=", "kind=", "title=")))

    found: dict[Site, None] = {}
    for module in _modules(paths, worth, SKIPPED):
        intakes = everywhere | module.intake_names()[0]
        for call, scope in module.calls:
            proposes, kind = _proposal(call, intakes)
            if proposes:
                sites = _resolve(module, kind, scope, call.lineno, paths)
                if module.path in PLUMBING:
                    sites = [site for site in sites if site.kinds is not None]
                found |= dict.fromkeys(sites)
            gated, name = _gated_tool(call)
            if gated:
                for site in _resolve(module, name, scope, call.lineno, paths):
                    kinds = None if site.kinds is None else frozenset(f"toolrpc.{kind}" for kind in site.kinds)
                    found[Site(site.where, site.line, kinds, f"toolrpc.{{{site.asked}}}")] = None
    return tuple(found)


def _kernel_action_uses(module: _Module) -> tuple[frozenset[str], frozenset[str]]:
    """The names bound to the kernel's ``Action`` in this file, and those bound to the kernel."""
    names, kernels = set(), set()
    if module.name == KERNEL:
        names.add("Action")
    for node in module.nodes:
        if isinstance(node, ast.Import):
            kernels |= {alias.asname for alias in node.names if alias.name == KERNEL and alias.asname}
        elif isinstance(node, ast.ImportFrom):
            source = module._source_of(node)
            for alias in node.names:
                if f"{source}.{alias.name}" == KERNEL:
                    kernels.add(alias.asname or alias.name)
                elif alias.name == "*" and source == KERNEL:
                    names.add("Action")
                elif alias.name == "Action" and _is_kernel_action(module, source):
                    names.add(alias.asname or alias.name)
    return frozenset(names), frozenset(kernels)


def _is_kernel_action(module: _Module, source: str) -> bool:
    if source == KERNEL:
        return True
    try:
        return getattr(module._load(source), "Action", None) is module._load(KERNEL).Action
    except _Unknown:
        return False


def _types_only(nodes: Iterable[ast.AST]) -> set[int]:
    """The nodes that can only be types: annotations, subscripts, the class of an ``isinstance``."""
    typed: set[int] = set()
    for node in nodes:
        parts: list[ast.AST | None] = []
        if isinstance(node, ast.arg | ast.AnnAssign):
            parts = [node.annotation]
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            parts = [node.returns]
        elif isinstance(node, ast.Subscript):
            parts = [node.slice]
        elif isinstance(node, ast.Call) and _last_name(node.func) in {"isinstance", "issubclass"}:
            parts = node.args[1:]
        for part in parts:
            typed |= {id(item) for item in ast.walk(part)} if part is not None else set()
    return typed


@functools.cache
def action_kind_sites(*paths: Path) -> tuple[Site, ...]:
    """Every ``Action`` built for the kernel in *paths*, or in the whole program."""
    found: dict[Site, None] = {}
    for module in _modules(paths, _NAMES_ACTION.search, ()):
        names, kernels = _kernel_action_uses(module)

        def is_action(node: ast.AST, names=names, kernels=kernels) -> bool:
            if isinstance(node, ast.Name):
                return node.id in names and isinstance(node.ctx, ast.Load)
            return isinstance(node, ast.Attribute) and node.attr == "Action" and (
                _last_name(node.value) in {*kernels, "kernel"})

        if not (names or kernels or "kernel.Action" in module.source):
            continue
        typed = _types_only(module.nodes)
        built = {id(call.func) for call, _scope in module.calls if is_action(call.func)}
        for call, scope in module.calls:
            if id(call.func) not in built:
                continue
            named = {keyword.arg: keyword.value for keyword in call.keywords}
            kind = named.get("kind") or (call.args[0] if call.args else None)
            sites = _resolve(module, kind, scope, call.lineno, paths)
            if module.path in PLUMBING:
                sites = [site for site in sites if site.kinds is not None]
            found |= dict.fromkeys(sites)
        for node, scope in module.scoped:
            if is_action(node) and id(node) not in built and id(node) not in typed:
                found[Site(_where(module, scope), node.lineno, None, "Action handed on")] = None
    return tuple(found)


@functools.cache
def handler_kind_sites(*paths: Path) -> tuple[Site, ...]:
    """What ``executor.register`` and ``irreversible.register`` are given, in *paths* or the program.
    An executor's name is the beginning of the kinds it runs."""
    found: dict[Site, None] = {}
    for module in _modules(paths, re.compile(r"\.register\(|irreversible").search, SKIPPED):
        imports = [(node, alias) for node in module.nodes if isinstance(node, ast.ImportFrom) for alias in node.names]
        holders = {"irreversible"} | {alias.asname for _node, alias in imports if alias.name == "irreversible"}
        bare = {alias.asname or alias.name for node, alias in imports
                if alias.name == "register" and (node.module or "").endswith("irreversible")}
        for call, scope in module.calls:
            func = call.func
            holder = _last_name(func.value) if isinstance(func, ast.Attribute) and func.attr == "register" else ""
            if "executor" in holder.lower() or holder in holders or isinstance(func, ast.Name) and func.id in bare:
                named = {keyword.arg: keyword.value for keyword in call.keywords}
                kind = call.args[0] if call.args else named.get("prefix") or named.get("kind")
                found |= dict.fromkeys(_resolve(module, kind, scope, call.lineno, paths))
    return tuple(found)
