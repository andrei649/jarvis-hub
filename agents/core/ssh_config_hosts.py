"""The machines named in the owner's ``~/.ssh/config``, offered while they type a gateway (H176).

Read only, and only to fill in the form: the connection itself never reads that file
(``hub_gateway_link``), so what it may add there (a proxy command, forwards, another user) stays
out. ``ssh -G`` is not used because a ``Match exec`` line would make it run a program.

What is understood: ``Host`` blocks with their patterns, ``Include``, and the first value of
``HostName``, ``User``, ``Port`` and ``IdentityFile``. A ``Match`` block is skipped. A machine that
is reached through another one (``ProxyJump``, ``ProxyCommand``) is listed as not usable, because
a gateway connects directly.
"""
from __future__ import annotations

import glob
import re
from fnmatch import fnmatchcase
from pathlib import Path

MAX_HOSTS, MAX_FILES, MAX_BYTES, MAX_DEPTH = 100, 50, 256 * 1024, 8
_WANTED = ("hostname", "user", "port", "identityfile", "proxyjump", "proxycommand")
_LINE = re.compile(r"\s*([A-Za-z][A-Za-z0-9]*)(?:\s*=\s*|\s+)(.*)")
_WORD = re.compile(r'"([^"]*)"|(\S+)')


def _words(text: str) -> list[str]:
    out = []
    for quoted, plain in _WORD.findall(text):
        if plain.startswith("#"):
            break
        out.append(plain or quoted)
    return out


def _settings(path: Path, blocks: list, scope: list[str] | None, budget: list[int], depth: int = 0) -> None:
    """Append ``(patterns, keyword, value)`` in reading order; *scope* None means a skipped block."""
    if depth > MAX_DEPTH or budget[0] <= 0:
        return
    budget[0] -= 1
    try:
        with path.open("rb") as source:
            text = source.read(MAX_BYTES).decode("utf-8", "replace")
    except OSError:
        return
    for line in text.splitlines():
        found = _LINE.fullmatch(line)
        if not found:
            continue
        keyword, words = found[1].lower(), _words(found[2])
        if keyword == "host":
            scope = words
            blocks.append((scope, "", ""))      # a name with no settings of its own is still one
        elif keyword == "match":
            scope = ["*"] if [w.lower() for w in words] == ["all"] else None
        elif scope is None or not words:
            continue
        elif keyword == "include":
            for name in words:
                where = Path(name).expanduser()
                for each in sorted(glob.glob(str(where if where.is_absolute() else Path("~/.ssh").expanduser() / where))):
                    _settings(Path(each), blocks, scope, budget, depth + 1)
        elif keyword in _WANTED:
            blocks.append((scope, keyword, words[0]))


def _applies(patterns: list[str], name: str) -> bool:
    if any(p.startswith("!") and fnmatchcase(name, p[1:]) for p in patterns):
        return False
    return any(fnmatchcase(name, p) for p in patterns if not p.startswith("!"))


def suggestions(path: Path | None = None) -> list[dict]:
    """One row for each plain ``Host`` name: what the form can be filled with."""
    blocks: list[tuple[list[str], str, str]] = []
    _settings(path or Path("~/.ssh/config").expanduser(), blocks, ["*"], [MAX_FILES])
    names = dict.fromkeys(name for patterns, _k, _v in blocks for name in patterns
                          if not re.search(r"[*?!]", name))
    rows = []
    for name in list(names)[:MAX_HOSTS]:
        values: dict[str, str] = {}
        for patterns, keyword, value in blocks:
            if keyword not in values and _applies(patterns, name):
                values[keyword] = value
        port = values.get("port", "")
        rows.append({
            "name": name, "host": values.get("hostname", name).replace("%h", name).replace("%%", "%"),
            "user": values.get("user", ""), "port": int(port) if re.fullmatch(r"\d{1,5}", port) else 22,
            "identity_file": "" if "%" in values.get("identityfile", "") else values.get("identityfile", ""),
            "usable": all(values.get(k, "none").lower() == "none" for k in ("proxyjump", "proxycommand"))})
    return rows
