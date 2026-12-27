"""Whether a call's arguments fit the tool's own schema, asked before a card reaches the owner.

A card for a call that cannot run spends the owner's yes on a certain failure, and a card with an
argument the tool never declared shows the owner a word that means nothing. The rules read here are
the ones a tool declares: ``required``, ``additionalProperties: false``, types, choices and limits,
in nested objects and lists too. A keyword this does not know is left to the tool. Values are never
repeated in the answer: they may be private.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_MAX_DEPTH = 12
_TYPES = {
    "object": lambda v: isinstance(v, Mapping),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, float) and v.is_integer()),
    "number": lambda v: not isinstance(v, bool) and isinstance(v, (int, float)),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}
#: Lower and upper bound per type, and how the size is read. The words follow "is too".
_LIMITS = ((str, "minLength", "maxLength", len, "short", "long"), (list, "minItems", "maxItems", len, "short", "long"),
           (int, "minimum", "maximum", lambda v: v, "small", "large"), (float, "minimum", "maximum", lambda v: v, "small", "large"))


def _name(path: str, key: object = None) -> str:
    text = path if key is None else (f"{path}.{key}" if path else str(key))
    return "'" + "".join(c if c.isprintable() else "?" for c in text)[:80] + "'"


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def problem(schema: Any, args: Any, *, patterns: bool = True, path: str = "", depth: int = 0) -> str | None:
    """What is wrong with *args*, as the end of a sentence that starts with the tool's name, or None.

    An optional argument that is ``null`` counts as left out, as the tools read it. *patterns* is
    off for a schema from outside: a hostile regular expression could hold the hub."""
    if not isinstance(schema, Mapping) or depth > _MAX_DEPTH:
        return None
    kinds = schema.get("type")
    checks = [_TYPES.get(kind) for kind in ([kinds] if isinstance(kinds, str) else kinds if isinstance(kinds, list) else [])
              if isinstance(kind, str)]
    if checks and all(checks) and not any(check(args) for check in checks if check):
        return f"takes {' or '.join([kinds] if isinstance(kinds, str) else kinds)} for {_name(path)}"
    choices = schema.get("enum")
    if isinstance(choices, list) and args not in choices:
        return f"does not know that value of {_name(path)}"
    if isinstance(args, bool):
        return None
    for kind, low, high, size, below, above in _LIMITS:
        if isinstance(args, kind):
            if _number(schema.get(low)) and size(args) < schema[low]:
                return f"is given a value of {_name(path)} that is too {below} (at least {schema[low]})"
            if _number(schema.get(high)) and size(args) > schema[high]:
                return f"is given a value of {_name(path)} that is too {above} (at most {schema[high]})"
            break
    if patterns and isinstance(args, str) and isinstance(schema.get("pattern"), str) and not re.search(schema["pattern"], args):
        return f"does not take that form of {_name(path)}"
    if isinstance(args, Mapping):
        return _object_problem(schema, args, patterns, path, depth)
    if isinstance(args, list) and isinstance(schema.get("items"), Mapping):
        for index, item in enumerate(args):
            found = problem(schema["items"], item, patterns=patterns, path=f"{path}[{index}]", depth=depth + 1)
            if found:
                return found
    return None


def _object_problem(schema: Mapping, args: Mapping, patterns: bool, path: str, depth: int) -> str | None:
    declared = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
    wanted = schema.get("required")
    required = [key for key in wanted if isinstance(key, str)] if isinstance(wanted, (list, tuple)) else []
    for key in required:
        if key not in args:
            return f"needs {_name(path, key)}, which is missing"
    if schema.get("additionalProperties") is False:
        for key in args:
            if key not in declared:
                return f"has no argument {_name(path, key)}"
    for key, value in args.items():
        if key in declared and not (value is None and key not in required):
            found = problem(declared[key], value, patterns=patterns, path=f"{path}.{key}" if path else str(key), depth=depth + 1)
            if found:
                return found
    return None
