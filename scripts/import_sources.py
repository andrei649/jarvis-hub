"""Where each assistant keeps its MCP servers and its standing permissions (H642).

Hermes, Claude Code, Codex and OpenClaw each have a file of their own for both. This module reads
them, writes nothing and starts nothing:

* :func:`servers_of` gives every server in the one form ``import_inactive.server_row`` checks.
* :func:`rules_of` gives every standing permission. One that lets a terminal command run without
  asking, in words Nerva has too, carries that ``pattern``. Every other one carries the reason why
  Nerva takes nothing from it.

A denial is never turned into anything. It takes away: a rule that would let through a command the
other assistant refused, or asked about, is not offered. When a file with rules cannot be read,
what it refuses is unknown, and no rule of that assistant is offered.
"""

from __future__ import annotations

import ast
import fnmatch
import functools
import itertools
import json
import math
import re
import shlex
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

#: ``~/.claude.json`` holds the history of every project beside the settings.
_MAX_STATE_BYTES = 32 * 1024 * 1024
MAX_RULES = 500
_MAX_RULE_FILES = 50

ALLOW, REFUSE = "allow", "refuse"

ASKS_ALREADY = "Nerva asks before every terminal command, this one too"
EVERY_COMMAND = "it lets every command run; Nerva has no such permission"
NOT_A_COMMAND = {
    "WebFetch": "it is about reading web pages, which your website blocklist decides in Nerva",
    "WebSearch": "it is about searching the web, which has no standing permission in Nerva",
    "Read": "it is about files; in Nerva you choose the folders in its own settings",
    "Edit": "it is about files; Nerva asks before it changes one, or for up to an hour in one folder of one chat",
    "mcp": "it is about a tool of an MCP server; in Nerva you choose a server's tools when you approve the server",
}
OTHER_TOOL = "Nerva has no permission that means the same"


@dataclass(frozen=True)
class Rule:
    """One standing permission of another assistant."""

    text: str                 # as it is written there
    effect: str               # ALLOW, or REFUSE for one that denies or asks
    pattern: str = ""         # the command rule Nerva would ask about, "" when there is none
    folder: str = ""          # the folder it is for, "" for all of them
    reason: str = ""          # why Nerva takes nothing from it


# ── reading ──────────────────────────────────────────────────────────────────


def _read(root: Path, relative: str, limit: int = 0) -> str | None:
    from scripts import import_inactive

    return import_inactive._read(root, relative, *((limit,) if limit else ()))


def _json(root: Path, relative: str, limit: int = 0) -> dict:
    text = _read(root, relative, limit)
    if text is None:
        return {}
    try:
        found = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{relative} could not be read as JSON") from exc
    if not isinstance(found, dict):
        raise ValueError(f"{relative} is not a list of settings by name")
    return found


def _toml(root: Path, relative: str) -> dict:
    text = _read(root, relative)
    try:
        return tomllib.loads(text) if text is not None else {}
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{relative} could not be read as TOML") from exc


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list:
    return value if isinstance(value, list) else []


def _claude_state(source: Any) -> dict:
    """``~/.claude.json``, beside the ``.claude`` folder."""
    return _json(source.root.parent, ".claude.json", _MAX_STATE_BYTES)


def _claude_projects(state: dict) -> list[tuple[str, dict]]:
    return [(str(path), project) for path, project in _mapping(state.get("projects")).items() if isinstance(project, dict)]


# ── MCP servers ──────────────────────────────────────────────────────────────


def _named(value: Any, where: str) -> list[tuple[Any, Any]]:
    if value is None:
        return []
    if not isinstance(value, dict):
        raise ValueError(f"{where} is not a list of servers by name")
    return list(value.items())


def _claude_server(server: Any, folder: str = "") -> Any:
    if not isinstance(server, dict):
        return server
    kind = server.get("type")
    out = {key: value for key, value in server.items() if key != "type"}
    if kind is not None and "transport" not in out:
        out["transport"] = kind
    if folder and "url" not in out:
        out.setdefault("cwd", folder)          # it was started in its project's folder
    return out


#: Codex' name for a setting, and the name that ``server_row`` reads.
_CODEX = {"http_headers": "headers", "tool_timeout_sec": "timeout", "startup_timeout_sec": "connect_timeout"}


def _codex_server(server: Any) -> Any:
    if not isinstance(server, dict):
        return server
    out = {_CODEX.get(key, key): value for key, value in server.items()
           if key not in ("enabled_tools", "disabled_tools")}
    tools = {theirs: server[ours] for ours, theirs in (("enabled_tools", "include"), ("disabled_tools", "exclude"))
             if ours in server}
    return {**out, "tools": tools} if tools else out


def servers_of(source: Any) -> tuple[dict, list[tuple[Any, Any]]]:
    """``(the installation's own settings, its servers as (name, settings) pairs)``. The settings
    are where its keys stand (``import_inactive._known_keys``). ``ValueError`` says why not."""
    from scripts import import_inactive

    if source.source == "hermes":
        config = import_inactive._config(source.root)
        return config, _named(config.get("mcp_servers"), "mcp_servers in config.yaml")
    if source.source == "codex":
        config = _toml(source.root, "config.toml")
        return config, [(name, _codex_server(server))
                        for name, server in _named(config.get("mcp_servers"), "mcp_servers in config.toml")]
    if source.source == "openclaw":
        config = _json(source.root, "openclaw.json")
        return config, _named(_mapping(config.get("mcp")).get("servers"), "mcp.servers in openclaw.json")
    state, settings = _claude_state(source), _json(source.root, "settings.json")
    found = [(name, _claude_server(server)) for config, file in ((state, ".claude.json"), (settings, "settings.json"))
             for name, server in _named(config.get("mcpServers"), f"mcpServers in {file}")]
    for path, project in _claude_projects(state):
        found += [(name, _claude_server(server, path)) for name, server in _named(
            project.get("mcpServers"), "mcpServers of a project in .claude.json")]
    # The same server in two projects is one server.
    once = {json.dumps(pair, sort_keys=True, default=str): pair for pair in found}
    keys = {name: value for name, value in state.items() if name != "projects"}
    return {**keys, **settings}, list(once.values())


# ── standing permissions ─────────────────────────────────────────────────────

_CLAUDE_RULE = re.compile(r"([A-Za-z_][\w*.-]*)(?:\((.*)\))?", re.DOTALL)


def _claude_rule(raw: Any, effect: str, folder: str) -> Rule:
    text = raw.strip() if isinstance(raw, str) else ""
    match = _CLAUDE_RULE.fullmatch(text)
    if match is None:
        # What an unreadable denial stops is unknown, so it may be anything.
        return Rule(text or "a rule that is not text", effect, "" if effect == ALLOW else "*", folder,
                    "it cannot be read")
    tool, body = match.group(1), (match.group(2) or "").strip()
    if effect == REFUSE and "*" in tool and fnmatch.fnmatchcase("Bash", tool):
        return Rule(text, effect, "*", folder, ASKS_ALREADY)      # it names the terminal among other tools
    if tool != "Bash":
        name = "mcp" if tool.startswith("mcp__") else "Edit" if tool in ("Write", "MultiEdit", "NotebookEdit") else tool
        return Rule(text, effect, folder=folder, reason=NOT_A_COMMAND.get(name, OTHER_TOOL))
    if body.endswith(":*"):
        body = body[:-2].rstrip() + " *"       # the older way to write it
    if body.strip() in ("", "*"):
        return Rule(text, effect, "*", folder, EVERY_COMMAND if effect == ALLOW else ASKS_ALREADY)
    return Rule(text, effect, body, folder, "" if effect == ALLOW else ASKS_ALREADY)


def _claude_rules(source: Any) -> list[Rule]:
    state = _claude_state(source)
    out: list[Rule] = []
    for file in ("settings.json", "settings.local.json"):
        permissions = _json(source.root, file).get("permissions")
        if permissions is None:
            continue
        if not isinstance(permissions, dict) or not all(
                isinstance(permissions.get(name) or [], list) for name in ("allow", "ask", "deny")):
            raise ValueError(f"the permissions in {file} cannot be read")
        for name, effect in (("allow", ALLOW), ("ask", REFUSE), ("deny", REFUSE)):
            out += [_claude_rule(raw, effect, "") for raw in permissions.get(name) or []]
        out += [Rule(f"additional folder {folder}", ALLOW, reason=NOT_A_COMMAND["Read"])
                for folder in _items(permissions.get("additionalDirectories")) if isinstance(folder, str)]
        if isinstance(mode := permissions.get("defaultMode"), str) and mode != "default":
            out.append(Rule(f"permission mode {mode}", ALLOW, reason="Nerva keeps its own approval mode"))
    for path, project in _claude_projects(state):
        tools = project.get("allowedTools") or []
        if not isinstance(tools, list):
            raise ValueError("the allowed tools of a project in .claude.json cannot be read")
        out += [_claude_rule(raw, ALLOW, path) for raw in tools]
    return out


def _prefix_rules(text: str, file: str) -> list[tuple[list[list[str]], str]]:
    """The ``prefix_rule(pattern=[...], decision="...")`` lines of a Codex rule file. It is read as
    an expression tree and never run; anything else in it makes the file unreadable."""
    unreadable = ValueError(f"{file} holds more than plain rules, so what it refuses is unknown")
    try:
        lines = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ValueError(f"{file} could not be read") from exc
    found = []
    for line in lines:
        call = line.value if isinstance(line, ast.Expr) else None
        if isinstance(call, ast.Constant):      # a comment written as text
            continue
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != "prefix_rule":
            raise unreadable
        try:
            given = {word.arg: ast.literal_eval(word.value) for word in call.keywords}
        except (ValueError, TypeError, RecursionError, MemoryError):
            raise unreadable from None
        pattern = [part if isinstance(part, list) else [part] for part in given.get("pattern") or []] \
            if isinstance(given.get("pattern"), list) else []
        if call.args or not pattern or not all(part and all(isinstance(w, str) and w for w in part) for part in pattern):
            raise unreadable
        found.append((pattern, str(given.get("decision", "allow"))))
    return found


def _codex_rules(source: Any) -> list[Rule]:
    config = _toml(source.root, "config.toml")
    out = [Rule(f"{name} = {config[name]}", ALLOW, reason="Nerva keeps its own approval mode")
           for name in ("approval_policy", "sandbox_mode") if isinstance(config.get(name), str)]
    out += [Rule(f"trusted project {path}", ALLOW, reason=NOT_A_COMMAND["Read"])
            for path, project in _mapping(config.get("projects")).items()
            if _mapping(project).get("trust_level") == "trusted"]
    folder = source.root / "rules"
    files = sorted(path.name for path in folder.glob("*.rules")) if folder.is_dir() and not folder.is_symlink() else []
    if len(files) > _MAX_RULE_FILES:
        raise ValueError(f"the rules folder holds more than {_MAX_RULE_FILES} files")
    for name in files:
        for pattern, decision in _prefix_rules(_read(source.root, f"rules/{name}") or "", f"rules/{name}"):
            effect = ALLOW if decision == "allow" else REFUSE
            commands = list(itertools.islice(itertools.product(*pattern), MAX_RULES + 1))
            if len(commands) > MAX_RULES:
                if effect == REFUSE:
                    raise ValueError(f"a rule in rules/{name} refuses more commands than Nerva reads")
                count = math.prod(len(part) for part in pattern)
                out.append(Rule(" ".join(part[0] if len(part) == 1 else json.dumps(part) for part in pattern), effect,
                                reason=f"it allows {count} commands at once, and Nerva reads at most {MAX_RULES}"))
                continue
            for words in commands:
                command = shlex.join(words) + " *"
                out.append(Rule(command if effect == ALLOW else f"{decision}: {command}", effect, command,
                                reason="" if effect == ALLOW else ASKS_ALREADY))
    return out


def _hermes_rules(source: Any) -> list[Rule]:
    from scripts import import_inactive

    config = import_inactive._config(source.root)
    out = [Rule(str(item), ALLOW, reason="it names a kind of risky command, not a command; Nerva asks each time")
           for item in _items(config.get("command_allowlist"))]
    mode = _mapping(config.get("approvals")).get("mode")
    # YAML reads an unquoted ``off`` as False.
    if mode is not None and str(mode) not in ("", "manual"):
        out.append(Rule(f"approvals {'off' if mode is False else mode}", ALLOW,
                        reason="Nerva keeps its own approval mode"))
    return out


def _openclaw_rules(source: Any) -> list[Rule]:
    agents = _mapping(_json(source.root, "exec-approvals.json").get("agents"))
    return [Rule(entry["pattern"], ALLOW, reason="it lets one program run with anything it is given; Nerva has no such "
                 "permission")
            for agent in agents.values() for entry in _items(_mapping(agent).get("allowlist"))
            if isinstance(entry, dict) and isinstance(entry.get("pattern"), str)]


_READERS = {"claude-code": _claude_rules, "codex": _codex_rules, "hermes": _hermes_rules, "openclaw": _openclaw_rules}


@functools.lru_cache(maxsize=4096)              # every permission is held against every denial
def _words(pattern: str) -> tuple[list[str], bool]:
    star = pattern.endswith(" *")
    head = pattern[:-2] if star else pattern
    try:
        return shlex.split(head), star
    except ValueError:                          # a quote is left open: from there on it may be anything
        return [*itertools.takewhile(lambda word: not re.search(r"[\"'\\]", word), head.split()), "*"], True


def words_of(pattern: str) -> str:
    """The words of *pattern* without the quotes and backslashes a shell takes off."""
    return " ".join(_words(pattern)[0])


def overlaps(one: str, other: str) -> bool:
    """Whether some command may fall under both patterns. When in doubt, yes."""
    if "*" in (one, other):
        return True
    (a, a_star), (b, b_star) = _words(one), _words(other)
    for mine, theirs in zip(a, b, strict=False):
        globs = [word for word in (mine, theirs) if re.search(r"[*?\[]", word)]
        if len(globs) == 2:
            return True
        if globs:                               # a * inside a word may stand for the rest of the line
            return (theirs if globs[0] == mine else mine).startswith(re.split(r"[*?\[]", globs[0])[0])
        if mine != theirs:
            return False
    if len(a) == len(b):
        return True
    longer, short_star = (a, b_star) if len(a) > len(b) else (b, a_star)
    # A * inside the longer one's rest may stand for nothing at all.
    return short_star or all(set(word) <= {"*"} for word in longer[min(len(a), len(b)):])


def rules_of(source: Any) -> list[Rule]:
    """Every standing permission of one installation. ``ValueError`` says why none can be read."""
    found = list(dict.fromkeys(_READERS[source.source](source)))
    refused = [rule for rule in found if rule.effect == REFUSE and rule.pattern]
    out = []
    for rule in found:
        if rule.effect == ALLOW and rule.pattern and not rule.reason:
            hit = next((no for no in refused if overlaps(rule.pattern, no.pattern)), None)
            if hit is not None:
                rule = replace(rule, reason=f"it would also let through what `{hit.text}` stops there")
        out.append(rule)
    return out


__all__ = ["ALLOW", "MAX_RULES", "REFUSE", "Rule", "overlaps", "rules_of", "servers_of", "words_of"]
