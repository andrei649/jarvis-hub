"""target_config.py: where terminal commands run, as the owner saved it (H219).

Two settings of the category ``terminal`` hold it: ``default_target``, the target of a command that
names none, and ``targets``, what the owner set for each one by name. Only the route
``PUT /api/environments/...`` writes them (``settings_db.ROUTE_ONLY``): it asks the Action Kernel and
the audit log first. A row of ``targets`` holds ``enabled`` and ``limits`` (``target_limits.py``, H280).

The hub's environment stays the outer switch. A target whose flag there is off (``TARGETS_FLAG`` for all of
them, ``LOCAL_HOST_FLAG``, ``SSH_HOST_FLAG``) cannot be chosen here and does not come on through here; what is saved only takes away from
:func:`.targets.default_targets`. A saved configuration that cannot be read or is not valid leaves no
target at all, so nothing runs somewhere the owner did not choose.

Which target a command goes to is settled once, when it is asked for, and stands on its card. A card
that waits while the owner chooses another target keeps the one it shows.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, NamedTuple

from agents.core.env_config import env_flag, other_spelling

from . import target_limits
from .execution import LOCAL_HOST_FLAG, SSH_HOST_FLAG
from .target_limits import RANGES, SESSION_MINUTES, TargetLimits
from .targets import TerminalTarget, default_targets

CATEGORY, DEFAULT_KEY, TARGETS_KEY = "terminal", "default_target", "targets"
TARGETS_FLAG = "JARVIS_TERMINAL_TARGETS"
#: Where a command goes that names no target while the owner has not chosen one.
UNCHOSEN = "local-host"
#: A row that is there by name only: no flag or setting switches it on.
_RESERVED = frozenset({"bonobo-windows"})
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_PAGE = "Build → Execution targets"


class TargetConfigError(ValueError):
    """``reason`` is one word for a program, the text a sentence for a person."""

    def __init__(self, reason: str, text: str) -> None:
        super().__init__(text)
        self.reason = reason


# ── what is saved ────────────────────────────────────────────────────────────

def _row_problem(name: object, row: object) -> str | None:
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        return "a name of a target has letters, digits, - and _, 64 at most"
    if not isinstance(row, Mapping) or set(row) - {"enabled", "limits"} or not isinstance(row.get("limits", {}), Mapping):
        return f"{name}: expected an object with enabled and limits"
    if type(row.get("enabled", True)) is not bool:
        return f"{name}: enabled is true or false"
    why = target_limits.problem(row.get("limits", {}))
    return why and f"{name}: {why}"


def problem(key: str, value: Any) -> str | None:
    """Why *value* is no valid setting ``terminal.<key>``, or None."""
    if key == DEFAULT_KEY:
        good = isinstance(value, str) and (not value or _NAME.fullmatch(value))
        return None if good else f"{key}: expected the name of an execution target, or empty"
    if not isinstance(value, Mapping) or len(value) > 64:
        return f"{key}: expected an object with at most 64 targets by name"
    return next((f"{key}: {why}" for name, row in value.items() if (why := _row_problem(name, row))), None)


def saved() -> dict[str, Any]:
    """``{"default": name or "", "targets": {name: {...}}}``. Raises when it cannot be read or is not valid."""
    from agents.core.settings_db import get_value

    default, targets = get_value(CATEGORY, DEFAULT_KEY, ""), get_value(CATEGORY, TARGETS_KEY, {})
    for key, value in ((DEFAULT_KEY, default), (TARGETS_KEY, targets)):
        if (why := problem(key, value)) is not None:
            raise TargetConfigError("target_config_invalid", f"The saved execution targets are not valid ({why}).")
    return {"default": default, "targets": {name: dict(row) for name, row in targets.items()}}


def effective_targets() -> tuple[TerminalTarget, ...]:
    """The targets as they are in force: what the environment declares, less what the owner switched off, each
    with the limits the owner set (H280)."""
    rows, found = saved()["targets"], []
    for target in default_targets():
        row = rows.get(target.name, {})
        found.append(replace(target, enabled=target.enabled and row.get("enabled", True),
                             limits=TargetLimits(**row.get("limits", {}))))
    return tuple(found)


def chosen_target() -> str:
    """The target of a command that names none. Raises like :func:`saved`: then nothing may run anywhere."""
    return saved()["default"] or UNCHOSEN


# ── how it is with one target ────────────────────────────────────────────────

def _flag(name: str) -> str:
    return other_spelling(name) or name


class Off(NamedTuple):
    """What keeps commands from a target: a word for the page, the variables it needs, a sentence."""

    code: str
    needs: tuple[str, ...]
    said: str


def why_off(target: TerminalTarget, sandbox: Any = None, *, switched_off: bool = False) -> Off | None:
    """What keeps commands from running on *target*, or None. *switched_off*: the owner did, on the page."""
    from agents.core.kernel import kernel_enabled

    if target.name in _RESERVED:
        return Off("reserved", (), "This name is reserved. No command can run there.")
    # Each flag is read by its own name, so that the check of the owner's switches can follow it.
    missing = [] if env_flag(TARGETS_FLAG) else [TARGETS_FLAG]
    if target.backend == "local" and not env_flag(LOCAL_HOST_FLAG):
        missing.append(LOCAL_HOST_FLAG)
    if target.backend == "ssh" and not env_flag(SSH_HOST_FLAG):
        missing.append(SSH_HOST_FLAG)
    off = tuple(_flag(name) for name in missing)
    if not kernel_enabled():
        off += (_flag("JARVIS_ACTION_KERNEL"),)
    if off:
        return Off("flags", off, f"Set {', '.join(off)} to 1 in the hub's .env and start the hub again.")
    if target.backend == "docker" and _backend(sandbox) != "docker":
        return Off("docker", (), "Docker does not answer on this computer. A command for a container never runs outside one.")
    if target.backend == "ssh" and not _reachable(target.name):
        hosts = _flag("JARVIS_TERMINAL_SSH_HOSTS")
        return Off("undeclared", (hosts,), f"No usable machine of this name is in {hosts}.")
    if switched_off or not target.enabled:
        return Off("switched_off", (), "You switched it off.")
    return None


def _backend(sandbox: Any) -> str:
    try:
        return str(sandbox.active_backend())
    except Exception:
        return "unavailable"


def _reachable(name: str) -> bool:
    from .ssh_transport import SshTransport

    try:
        return SshTransport.from_env().host_for(name) is not None
    except (OSError, TypeError, ValueError):
        return False


def _said(target: TerminalTarget, sandbox: Any) -> str:
    why = why_off(target, sandbox)
    return why.said if why else ""


def refusal(name: object, agent: str, *, sandbox: Any = None, chosen: bool = False) -> TargetConfigError | None:
    """Why a command that *agent* asks for cannot run on *name*, told before the owner is asked for a yes;
    None when it can. *chosen*: nobody named it, so it is the owner's choice and what is missing is said in full."""
    rows = {row.name: row for row in effective_targets()}
    row = rows.get(name) if isinstance(name, str) else None
    shown = str(name)[:64]
    way = f" The owner chooses where commands run under {_PAGE}." if chosen else ""
    if row is None:
        return TargetConfigError("target_missing", f"There is no execution target named {shown!r}. Nothing ran.{way}")
    if not row.enabled:
        return TargetConfigError("target_disabled", f"The execution target {shown} is off. {_said(row, sandbox)} Nothing ran.{way}")
    if "*" not in row.allowed_agents and agent not in row.allowed_agents:
        return TargetConfigError("agent_not_allowed", f"{agent} may not use the execution target {shown}. Nothing ran.")
    if chosen and row.backend == "docker" and _backend(sandbox) != "docker":
        return TargetConfigError("docker_backend_unavailable", f"{_said(row, sandbox)} Nothing ran.{way}")
    return None


def within_limits(name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """*args* of a command for *name* with the times it gets there, so its card says how long it may take."""
    limits = next((row.limits for row in effective_targets() if row.name == name), TargetLimits())
    times = {"background_minutes": limits.minutes(args.get("background_minutes"))}
    if args.get("timeout") is not None:
        times["timeout"] = limits.seconds(args["timeout"])
    return {**args, **{key: value for key, value in times.items() if value is not None}}


def on_this_computer(name: str) -> bool:
    """Whether *name* works with the folders of the computer the hub runs on."""
    return any(row.name == name and row.backend == "local" for row in default_targets())


def view(sandbox: Any = None, last_used: Mapping[str, str] | None = None, containers: Any = None) -> dict[str, Any]:
    """Every target for the page: what it is, whether commands can run there, and what keeps them from it."""
    now, declared = saved(), {row.name: row for row in default_targets()}
    chosen, rows = now["default"] or UNCHOSEN, []
    for row in effective_targets():
        enabled = now["targets"].get(row.name, {}).get("enabled", True)
        why = why_off(row, sandbox, switched_off=not enabled)
        rows.append({
            "name": row.name, "backend": row.backend, "usable": why is None, "enabled": enabled,
            "why": why and {"code": why.code, "needs": list(why.needs), "said": why.said},
            "chosen": row.name == chosen, "last_used": (last_used or {}).get(row.name),
            "limits": row.limits.shown(), "can_limit": list(target_limits.supported(row.backend, session=True)),
            "cannot": target_limits.unsupported(row.backend, row.limits),
            "session": containers.view(row.name) if containers is not None and row.backend == "docker" else None,
        })
    return {"targets": rows, "chosen": chosen, "saved": bool(now["default"]),
            "missing": None if chosen in declared else chosen, "ranges": {name: list(RANGES[name]) for name in RANGES},
            "session_minutes": SESSION_MINUTES}


# ── a change ─────────────────────────────────────────────────────────────────

def _limits_to_keep(target: TerminalTarget, limits: Mapping[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in limits.items() if value is not None and value is not False}
    if (why := target_limits.problem(kept)) is not None:
        raise TargetConfigError("limit_invalid", f"{why}.")
    if (why := target_limits.unsupported(target.backend, TargetLimits(**kept))):
        raise TargetConfigError("limit_unsupported", why)
    if kept.get("cpus", 0) > (have := os.cpu_count() or 1):
        raise TargetConfigError("limit_invalid", f"This computer has {have} processors.")
    return kept


def plan(name: str, *, enabled: bool | None = None, limits: Mapping[str, Any] | None = None, choose: bool = False,
         sandbox: Any = None) -> dict[str, Any]:
    """The settings to write for one change, or raise why it cannot be made. Call it under the settings lock:
    it starts from what is saved now."""
    now, declared = saved(), {row.name: row for row in default_targets()}
    if name not in declared:
        raise TargetConfigError("target_missing", f"There is no execution target named {name[:64]!r}.")
    if name in _RESERVED:
        raise TargetConfigError("target_reserved", _said(declared[name], sandbox))
    if choose:
        target = next(row for row in effective_targets() if row.name == name)
        if (why := why_off(target, sandbox)) is not None:
            raise TargetConfigError("target_unusable", why.said)
        return {DEFAULT_KEY: name}
    row = {**now["targets"].get(name, {}), **({} if enabled is None else {"enabled": enabled})}
    if limits is not None:
        row["limits"] = _limits_to_keep(declared[name], limits)
    row = {key: value for key, value in row.items() if value not in (True, {})}       # as shipped: nothing to keep
    targets = {key: value for key, value in now["targets"].items() if key != name}
    return {TARGETS_KEY: {**targets, **({name: row} if row else {})}}


__all__ = ["CATEGORY", "DEFAULT_KEY", "TARGETS_KEY", "UNCHOSEN", "TargetConfigError", "chosen_target", "effective_targets",
           "on_this_computer", "plan", "problem", "refusal", "saved", "view", "why_off", "within_limits"]
