"""Where the program puts tasks on the autonomy queue, read from its source.

:func:`task_kind_sites` finds every call that proposes a task and works out the kinds it can
propose. A call whose kind is only known at run time comes back with ``kinds=None``, so the
caller has to account for it by name.

What counts as a proposal: a call of one of the intake names below, a call that hands one of
them its arguments (``asyncio.to_thread(irreversible.enqueue, orch, KIND, ...)``), a call of
any name with the shape of one (``autonomy_level=``, or ``kind``, ``title`` and ``payload``
together), and a gated ToolRPC tool registered without an intake of its own, because calling
it proposes ``toolrpc.<name>``. A proposal that is none of these (built from a stored partial,
or written to the table by hand) is not seen.
"""

from __future__ import annotations

import ast
import functools
import importlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: The intake itself: it passes on the kind it was given (a literal kind there still counts).
PLUMBING = ("agents/core/autonomy/queue.py", "agents/core/autonomy/worker.py",
            "agents/core/kernel/binding.py")
INTAKES = frozenset({"enqueue", "_enqueue", "govern_enqueue", "_governed_enqueue", "enqueue_mediated"})
#: Not this hub's queue: vendored programs, and checks that fill a throwaway queue of their own.
SKIPPED = ("agents/vendor/", "agents/core/observability/reality_harness.py",
           "agents/core/observability/media_reality.py")


@dataclass(frozen=True)
class Site:
    where: str                       # "agents/core/x.py::Class.method"
    line: int
    kinds: frozenset[str] | None     # None: decided at run time


class _Unknown(Exception):
    pass


def _last_name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


class _Module:
    def __init__(self, path: Path) -> None:
        self.path = path.relative_to(ROOT).as_posix()
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        parts = list(path.relative_to(ROOT).with_suffix("").parts)
        self.name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        self.package = self.name if parts[-1] == "__init__" else self.name.rpartition(".")[0]

    def _imported(self, name: str):
        """What an ``import`` anywhere in the file binds *name* to."""
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                if (alias.asname or alias.name) != name:
                    continue
                source = importlib.import_module("." * node.level + (node.module or ""), self.package)
                if not hasattr(source, alias.name):
                    return importlib.import_module(f"{source.__name__}.{alias.name}")
                return getattr(source, alias.name)
        raise _Unknown

    def _named(self, name: str, function: ast.AST | None):
        bound = {arg.arg for arg in ast.walk(function) if isinstance(arg, ast.arg)} if function else set()
        bound |= {node.id for node in ast.walk(function) if isinstance(node, ast.Name)
                  and isinstance(node.ctx, ast.Store)} if function else set()
        if name in bound:
            raise _Unknown
        module = importlib.import_module(self.name)
        return getattr(module, name) if hasattr(module, name) else self._imported(name)

    def _value(self, node: ast.AST, scope: list[ast.AST]):
        function = next((item for item in reversed(scope) if not isinstance(item, ast.ClassDef)), None)
        if isinstance(node, ast.Name):
            return self._named(node.id, function)
        if isinstance(node, ast.Attribute):
            if _last_name(node.value) in {"self", "cls"}:
                owner = next((item for item in reversed(scope) if isinstance(item, ast.ClassDef)), None)
                held = getattr(importlib.import_module(self.name), owner.name, None) if owner else None
            else:
                held = self._value(node.value, scope)
            if not hasattr(held, node.attr):
                raise _Unknown
            return getattr(held, node.attr)
        raise _Unknown

    def kinds(self, node: ast.AST | None, scope: list[ast.AST], prefix: str = "") -> frozenset[str] | None:
        if isinstance(node, ast.IfExp):
            both = [self.kinds(part, scope, prefix) for part in (node.body, node.orelse)]
            return None if None in both else both[0] | both[1]
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return frozenset({prefix + node.value})
        try:
            value = self._value(node, scope)
        except _Unknown:
            return None
        return frozenset({prefix + value}) if isinstance(value, str) else None


def _proposal(call: ast.Call) -> tuple[bool, ast.AST | None]:
    """``(is it a proposal, the expression of its kind)``."""
    name, args = _last_name(call.func), list(call.args)
    if name not in INTAKES:
        for index, arg in enumerate(args):
            if _last_name(arg) in INTAKES and len(args) > index + 1:
                name, args = _last_name(arg), args[index + 1:]
                break
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    shaped = "autonomy_level" in named or {"kind", "title", "payload"} <= set(named)
    if name not in INTAKES and (not shaped or name[:1].isupper() or name[:2].strip("_")[:1].isupper()):
        return False, None
    kind = named.get("kind") or (args[1] if len(args) > 1 else None)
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


def _calls(node: ast.AST, scope: list[ast.AST]) -> Iterator[tuple[ast.Call, list[ast.AST]]]:
    for child in ast.iter_child_nodes(node):
        inner = isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        if isinstance(child, ast.Call):
            yield child, scope
        yield from _calls(child, [*scope, child] if inner else scope)


@functools.cache
def task_kind_sites(*paths: Path) -> tuple[Site, ...]:
    """Every proposal in *paths*, or in the whole of ``agents/``."""
    found = []
    for path in paths or sorted((ROOT / "agents").rglob("*.py")):
        if path.relative_to(ROOT).as_posix().startswith(SKIPPED):
            continue
        source = path.read_text(encoding="utf-8")
        if not any(word in source for word in ("enqueue", "autonomy_level", "register_tool", "payload=")):
            continue
        module = _Module(path)
        for call, scope in _calls(module.tree, []):
            where = f"{module.path}::{'.'.join(item.name for item in scope)}"
            proposes, kind = _proposal(call)
            if proposes:
                kinds = module.kinds(kind, scope)
                if kinds is not None or module.path not in PLUMBING:
                    found.append(Site(where, call.lineno, kinds))
            gated, name = _gated_tool(call)
            if gated:
                found.append(Site(where, call.lineno, module.kinds(name, scope, "toolrpc.")))
    return tuple(found)
