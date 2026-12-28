"""Owner-configured slash aliases and fixed commands through governed ToolRPC."""

from __future__ import annotations

import re
from functools import lru_cache

from . import settings_db

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_MAX_COMMANDS = 128
_MAX_TEXT = 2000
#: Refusals of the terminal that say in words why nothing ran.
_SAID = frozenset({"hardline_denied", "target_missing", "target_disabled", "docker_backend_unavailable", "target_config_unreadable"})


def configuration_problem(value) -> str | None:
    """Keep bad settings out of the admin store and fail closed at dispatch."""
    if type(value) is not dict or len(value) > _MAX_COMMANDS:
        return "quick_commands: expected a map of at most 128 commands"
    names = set()
    for name, spec in value.items():
        if type(name) is not str or not _NAME.fullmatch(name) or name.lower() in names:
            return "quick_commands: names must be unique slash-command identifiers (max 64 characters)"
        names.add(name.lower())
        from .commands import ALIASES

        if name.lower() == "nerva":
            return "quick_commands: /nerva is the built-in command fallback; choose another name"
        if name.lower() in ALIASES:
            # H057 review m5: a built-in alias is resolved before quick commands, so this
            # one could never run; say so instead of storing a dead command.
            return (f"quick_commands: /{name} is a built-in alias of /{ALIASES[name.lower()]}; "
                    "choose another name")
        if type(spec) is not dict:
            return f"quick_commands: /{name} needs an alias or exec object"
        if spec.get("type") == "alias":
            target = spec.get("target")
            if set(spec) != {"type", "target"} or type(target) is not str or not 1 <= len(target) <= _MAX_TEXT:
                return f"quick_commands: /{name} needs a bounded alias target"
            from .commands import CommandRegistry

            parsed = CommandRegistry.parse(target if target.startswith("/") else f"/{target}")
            if parsed is None or parsed[0] in {"new", "reset", "undo"}:
                return f"quick_commands: /{name} has an invalid alias target"
        elif spec.get("type") == "exec":
            command = spec.get("command")
            if set(spec) != {"type", "command"} or type(command) is not str or not command.strip() or len(command) > 4000:
                return f"quick_commands: /{name} needs a fixed shell command of at most 4000 characters"
        else:
            return f"quick_commands: /{name} type must be alias or exec"
    for name in names:
        seen = set()
        current = name
        while current in names:
            if current in seen:
                return f"quick_commands: alias cycle involving /{current}"
            seen.add(current)
            spec = value[next(key for key in value if key.lower() == current)]
            if spec["type"] != "alias":
                break
            target = spec["target"]
            from .commands import CommandRegistry

            current = CommandRegistry.parse(target if target.startswith("/") else f"/{target}")[0]
    return None


def configured() -> dict:
    value = settings_db.get_value("commands", "quick_commands", {})
    return {name.lower(): spec for name, spec in value.items()} if configuration_problem(value) is None else {}


def _names(raw, name: str) -> bool:
    return type(raw) is dict and any(type(key) is str and key.lower() == name for key in raw)


def named(name: str) -> bool:
    """Whether the owner's stored quick commands name ``/name`` — a stored value that
    fails validation included: dispatch refuses such a name, and H058 judges it first."""
    return _names(settings_db.get_value("commands", "quick_commands", {}), name)


def stored_names() -> frozenset[str]:
    """Every name :func:`named` says yes to, read once for a whole list."""
    raw = settings_db.get_value("commands", "quick_commands", {})
    return frozenset(key.lower() for key in raw if type(key) is str) if type(raw) is dict else frozenset()


@lru_cache(maxsize=1)
def _built_in() -> frozenset[str]:
    from .commands import ALIASES, build_default_registry

    registry = build_default_registry()
    return frozenset(ALIASES) | {word for command in registry.commands() for word in (command.name, *command.aliases)}


def alias_target(name: str) -> str | None:
    """The built-in command the owner's alias ``/name`` ends at (:func:`alias_call`), or None."""
    call = alias_call(name)
    return call[0] if call is not None else None


def alias_call(name: str, args: str = "") -> tuple[str, str] | None:
    """The built-in command that ``/name args`` runs, and its words, those of the owner's alias
    first; None when it is no alias: a built-in's own name is none (dispatch takes the built-in
    first), and a store that cannot be read or is invalid names nothing (dispatch then refuses it)."""
    from .commands import CommandRegistry

    if name in _built_in():
        return None
    try:
        mapping = configured()
    except Exception:
        return None
    while (spec := mapping.get(name)) is not None and spec["type"] == "alias":      # no cycle: configured()
        target = spec["target"]
        name, args = CommandRegistry.parse(f"{target if target.startswith('/') else '/' + target} {args}".strip())
        if name in _built_in():
            return name, args
    return None


async def dispatch_quick(registry, name, args, *, text, orch, principal, seen, agent=""):
    from .commands import CommandOutcome
    from .slash_access import refusal

    raw = settings_db.get_value("commands", "quick_commands", {})
    if not _names(raw, name):
        return None
    # H058: quick commands are never in the registry, so the access gate is asked again
    # here on the raw typed name (Hermes #44727) — before any configuration or input
    # check, so a non-owner gets the audited denial, never a reply about the owner's
    # store; an alias target is judged once more when it re-enters the registry below.
    denied = await refusal(registry, name, orch=orch, principal=principal, quick=True)
    if denied is not None:
        return denied
    if configuration_problem(raw) is not None:
        return CommandOutcome(name, "refused", "Invalid quick-command configuration; nothing changed.")
    mapping = {key.lower(): spec for key, spec in raw.items()}
    if name in seen or len(seen) >= 8 or len(text.strip()) > _MAX_TEXT:
        return CommandOutcome(name, "refused", "Quick-command alias cycle or oversized input; nothing changed.")
    spec = mapping[name]
    if spec["type"] == "alias":
        target = spec["target"]
        expanded = f"{target if target.startswith('/') else '/' + target} {args}".strip()
        if len(expanded) > _MAX_TEXT:
            return CommandOutcome(name, "refused", "Quick-command alias is too long; nothing changed.")
        return await registry.dispatch(expanded, orch=orch, principal=principal, agent=agent,
                                       _quick_seen=seen | {name})

    # H080: an alias is asked about where it ends, a fixed command here. Its text is the owner's setting.
    from .command_hooks import ask

    asked = await ask(name, "", orch=orch, principal=principal)
    if asked.outcome is not None:
        return asked.outcome
    if asked.waited and (denied := await refusal(registry, name, orch=orch, principal=principal, quick=True)) is not None:
        return denied
    server = getattr(orch, "tool_rpc", None)
    if not callable(getattr(server, "handle", None)):
        return CommandOutcome(name, "refused", "Governed terminal execution is unavailable.")
    registry._started(name)
    try:
        from .approval_outcomes import owners_own_request
        from .environments.target_config import chosen_target

        with owners_own_request():
            result = await server.handle({"tool": "terminal_run", "args": {
                "target": chosen_target(), "command": spec["command"],
            }}, actor="jarvis")
    except Exception:
        return CommandOutcome(name, "failed", "Governed quick-command intake failed.", own_words=True)
    if type(result) is not dict:
        return CommandOutcome(name, "failed", "Invalid governed terminal response.", own_words=True)
    if result.get("reason") == "approval_required" and type(result.get("task_id")) is int:
        return CommandOutcome(name, "queued", f"Quick command queued for approval: {result['task_id']}.")
    if result.get("reason") in _SAID and isinstance(result.get("detail"), str):
        return CommandOutcome(name, "refused", result["detail"], own_words=True)
    if result.get("ok") is not True:
        return CommandOutcome(name, "refused", "Governed quick-command request refused; check the hub log.")
    value = result.get("result")
    output = str(value.get("stdout") or value.get("stderr") or "Command returned no output.") if type(value) is dict else str(value or "Command returned no output.")
    from .security.log_redaction import SecretRedactionFilter

    try:
        redact = getattr(getattr(orch, "secret_broker", None), "redact", None)
        output = redact(output) if callable(redact) else output
        output = SecretRedactionFilter().redact_text(output)
    except Exception:
        return CommandOutcome(name, "failed", "Command output could not be safely shown.", own_words=True)
    status = "failed" if type(value) is dict and (value.get("ok") is False or value.get("exit_code", 0) != 0) else "answered"
    return CommandOutcome(name, status, output[:20_000])


def help_lines(registry, principal=None) -> list[str]:
    from .slash_access import answers_the_room

    return [f"/{name} — quick {spec['type']}  (owner)" for name, spec in sorted(configured().items())
            if registry.get(name) is None and answers_the_room(principal, name, quick=True)]
