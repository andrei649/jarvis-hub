"""H498 — what an administrator may pin about one agent, in the managed ``config.yaml``::

    agents:
      vision:
        llm_policy: local
        approved_models: ["qwen3:30b"]

The address is the one ``nerva config explain agents.<id>.<field>`` uses. A key of the category
that is a declared setting (``agents.agent_timeout_seconds``) stays a setting.

A pin lies over ``agents.yaml`` and the owner's roster, field by field. The router asks for
``llm_policy`` and ``approved_models`` on every call, so a change of those two applies at once;
the hub reads the other fields when it starts. A pin never loosens what the code fixes: an agent
that works only on this machine stays there, and one that answers only through the cloud cannot
be made local. Such a pin is refused with the file, like a value a setting's declaration refuses.

An agent's own model and its on/off switch are the setting ``llm.agent_overrides`` (H260), which
is pinned like any other setting.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from . import managed_scope

logger = logging.getLogger("nerva.managed")

CATEGORY = "agents"
#: What an agent's row may hold a pin of, and what the value has to be.
FIELDS = {
    "llm_policy": "auto, claude, cloud or local",
    "approved_models": "a list of model names (empty: no limit)",
    "tools": "a list of tool names or patterns (empty: none)",
    "plugins": "a list of plugin names (empty: none)",
    "channel": "a channel name",
    "status": "active or retired",
    "name": "a display name",
}
_LISTS = ("approved_models", "tools", "plugins")
_ELSEWHERE = {"model": "llm.agent_overrides.{agent}.model", "enabled": "llm.agent_overrides.{agent}.enabled"}

#: The last pin of each field that was valid, in this process: an administrator's typo while the
#: hub runs must not hand the field back to the owner.
_LAST_VALID: dict[tuple[str, str], Any] = {}


def is_agent_pin(category: str, key: str, value: Any) -> bool:
    """Whether a pin names an agent rather than a setting of the category."""
    from .settings_db import _SPEC

    return category == CATEGORY and (category, key) not in _SPEC and isinstance(value, Mapping)


def problem(agent: str, field: str, value: Any) -> str | None:
    """Why *value* cannot be pinned for *agent*, or None."""
    from .agent_roster import NAME_CHARS, PROTECTED, STATUSES

    expected = f"expected {FIELDS[field]}"
    if field in _LISTS:
        good = isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)
        return None if good else expected
    if not isinstance(value, str) or not value.strip():
        return expected
    if field == "llm_policy":
        from .llm import hybrid_router as router

        if value not in (router.POLICY_AUTO, router.POLICY_CLAUDE, router.POLICY_CLOUD, router.POLICY_LOCAL):
            return expected
        if agent in router.LOCAL_ONLY_AGENTS and value != router.POLICY_LOCAL:
            return f"{agent} always stays on this machine"
        if agent in router.CLOUD_ONLY_AGENTS and value != router.POLICY_CLOUD:
            return (f"{agent} answers only through a cloud model; pin llm.agent_overrides.{agent}.enabled: false "
                    "to keep this agent from answering")
    if field == "status":
        if value not in STATUSES:
            return expected
        if value != "active" and agent in PROTECTED:
            return f"{agent} cannot be retired: every turn no other agent takes goes to this agent"
    if field == "name" and len(" ".join(value.split())) > NAME_CHARS:
        return f"a display name has at most {NAME_CHARS} characters"
    return None


def judge(agent: str, pins: Mapping[str, Any], source: str) -> tuple[list[str], list[str], list[str]]:
    """``(problems, details, warnings)`` for one agent's pins, as ``managed_scope`` lists them:
    a value the field refuses is a problem; a field that is not one here is only warned about."""
    problems, details, warnings = [], [], []
    for field, value in pins.items():
        name = f"{CATEGORY}.{agent}.{field}"
        if field in _ELSEWHERE:
            warnings.append(f"{source}: {name} pins nothing; pin {_ELSEWHERE[field].format(agent=agent)}")
        elif field not in FIELDS:
            warnings.append(f"{source}: {name} is not something an administrator pins here; it pins nothing")
        elif why := problem(agent, field, value):
            problems.append(f"{source}: {name} is refused by its declaration")
            details.append(f"{source}: {name}: {why}")
    return problems, details, warnings


def _held(agent: str, current: managed_scope.Scope | None = None) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    """``({field: value}, the pin, {field: the pin it is kept from})`` for *agent*. A field the file
    gives no valid value for keeps the last valid one: the one this process read (kept from None),
    else the one the profile's hub recorded (H248, ``settings_db.record_pins_in_force``)."""
    from . import settings_db

    pin = settings_db._pin_for(CATEGORY, agent, current)
    if pin is None or not is_agent_pin(CATEGORY, agent, pin.value):
        return {}, None, {}
    out, kept, record = {}, {}, pin if pin.recorded else None
    for field, value in pin.value.items():
        if field not in FIELDS:
            continue
        if problem(agent, field, value) is None:
            out[field] = value
            if pin.recorded:
                kept[field] = pin
            else:
                _LAST_VALID[(agent, field)] = value
        elif (agent, field) in _LAST_VALID:
            out[field], kept[field] = _LAST_VALID[(agent, field)], None
        else:
            record = record or settings_db._recorded_pins().get(f"{CATEGORY}.{agent}")
            last = record.value.get(field) if record and isinstance(record.value, Mapping) else None
            if last is not None and record.source == pin.source and problem(agent, field, last) is None:
                out[field], kept[field] = last, record
    return out, pin, kept


def pins(agent: str, current: managed_scope.Scope | None = None) -> tuple[dict[str, Any], str]:
    """``({field: value}, the file)``: what is pinned for *agent* now. Never raises: a reader must
    not fail on the managed layer."""
    try:
        out, pin, _kept = _held(agent, current)
        return (out, pin.source) if pin is not None else ({}, "")
    except Exception:  # noqa: BLE001
        logger.warning("managed agents: the pins could not be read", exc_info=True)
        return {}, ""


def kept(agent: str) -> dict[str, Any]:
    """The fields whose last valid pin stands in for what the file says now, and the hub's record
    it comes from (None: this process read it)."""
    return _held(agent)[2]


def in_force(current: managed_scope.Scope) -> dict[str, Any]:
    """``{"agents.<id>": pin}`` for the hub's record; forgets each field that is no longer pinned."""
    from . import settings_db

    rows = {agent: row for agent, row in (current.settings.get(CATEGORY) or {}).items()
            if is_agent_pin(CATEGORY, agent, row)}
    if not settings_db._unread_pin_files(current):
        for agent, field in [name for name in list(_LAST_VALID) if name[1] not in rows.get(name[0], {})]:
            _LAST_VALID.pop((agent, field), None)
    out = {}
    for agent in rows:
        values, pin, stood_in = _held(agent, current)
        if values:
            before = settings_db._recorded_pins().get(f"{CATEGORY}.{agent}") if stood_in else None
            out[f"{CATEGORY}.{agent}"] = settings_db._Pin(
                values, pin.source, pin.referenced or bool(before and before.referenced), True)
    return out


def pinned(agent: str, field: str) -> Any:
    """The value pinned for one field, or None."""
    return pins(agent)[0].get(field)


def over(rows: Mapping[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """``(the registry's rows with the pins on top, {agent: what each pin replaced and its file})``.
    A pin for an agent that is not in the registry waits until there is one."""
    try:
        current = managed_scope.scope()
    except Exception:  # noqa: BLE001
        logger.warning("managed agents: the managed scope could not be read", exc_info=True)
        return dict(rows), {}
    out, replaced = {}, {}
    for agent, row in rows.items():
        found, source = pins(agent, current)
        out[agent] = {**row, **found}
        if found:
            replaced[agent] = {"source": source, "before": {field: row.get(field) for field in found}}
    return out, replaced


def check_write(agent: str, field: str, value: Any) -> None:
    """Refuse a change of the registry the managed layer does not allow: any, in managed mode or
    while a managed file cannot be read, and one that would change a pinned field."""
    current = managed_scope.check_writable()
    found, source = pins(agent, current)
    if field in found and not managed_scope.same(found[field], value):
        raise managed_scope.ManagedRefused(managed_scope.setting_refusal(CATEGORY, agent, (field,), source),
                                           names=[f"{CATEGORY}.{agent}.{field}"], source=source)


__all__ = ["CATEGORY", "FIELDS", "check_write", "in_force", "is_agent_pin", "judge", "kept", "over", "pinned", "pins",
           "problem"]
