"""H248 — one effective-value view over Nerva's configuration planes, with provenance.

Nerva's configuration lives in several planes that each already know their own
precedence: the declared defaults and the settings store (``settings_db``), ``${env:…}``
references inside a stored value (H255), the selected product posture's forced values,
the administrator's managed pins (G1), the environment (process, repo ``.env``, data-home
``.env``, managed ``.env``; ``env_provenance``) and the agent registry (``agents.yaml``
under the owner's roster, H202). :func:`explain` answers, for one name, *what value is in
effect and which plane supplied it*, listing every plane that has a say in order, the
one in effect marked. It reads; it never writes, and it never returns a secret's value
(a credential setting is masked, an environment variable is reported set/unset only).

Names: ``category.key`` (a setting), ``NERVA_X`` / ``JARVIS_X`` or any name the
environment registry declares (an environment variable), ``agents.<id>.<field>`` (the
agent registry).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

MASK = "••••••"
AGENT_FIELDS = ("model", "status", "tier", "llm_policy", "channel", "approved_models", "plugins", "tools", "name")
#: G1 — what a pin its declaration refuses means for the value readers get (the managed
#: layer's ``note``). The last valid pin stays in force: the one this process read, or the one
#: the profile's hub recorded (H248, ``settings_db.record_pins_in_force``).
KEPT_PIN = "the pinned value is invalid: the last valid pin, read before it changed, stays in force"
RECORDED_PIN = ("the administrator's file gives no valid pin now: this is the last valid one, as this profile's hub "
                "recorded it, and a hub refuses to start until the file is fixed")
UNAPPLIED_PIN = ("the pinned value is invalid and not applied: no hub of this profile recorded a valid pin before "
                 "it, and a hub refuses to start on it until it is fixed")


def _masked(value: Any, secret: bool) -> Any:
    """A whole secret masked; otherwise every credential-shaped leaf (review M2)."""
    from agents.core import settings_db

    if secret:
        return MASK if value not in (None, "", [], {}) else value
    return settings_db.masked_leaves(value)


def _stored_raw(category: str, key: str) -> tuple[bool, Any]:
    """``(found, stored value)`` read straight from the store, before any overlay; a
    secret comes back decrypted (the caller masks it)."""
    from agents.core import settings_db

    path = Path(settings_db.DB_PATH)
    if not path.exists():
        return False, None
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (category, key)).fetchone()
    finally:
        conn.close()
    if row is None:
        return False, None
    return True, settings_db._decrypt_if_secret(json.loads(row[0]))


def explain_setting(category: str, key: str) -> dict[str, Any] | None:
    """The planes behind one setting, in the order they apply; None when nothing declares
    or stores it."""
    from agents.core import settings_db

    spec = settings_db._SPEC.get((category, key))
    row = next((r for r in settings_db.get_category(category) if r["key"] == key), None)
    if spec is None and row is None:
        return None
    secret = settings_db.secret_for_view(category, key, (row or spec or {}).get("kind", ""))
    found, stored = _stored_raw(category, key)
    layers: list[dict[str, Any]] = []
    if spec is not None:
        layers.append({"plane": "default", "source": "declared in agents/core/settings_db.py",
                       "value": _masked(spec.get("value"), secret)})
    if found:
        differs = spec is None or not settings_db._same_value(stored, spec.get("value"))
        layers.append({"plane": "store", "source": str(settings_db.DB_PATH),
                       "value": _masked(stored, secret), "overrides": differs})
    refs = (row or {}).get("env_refs") or []
    expands = any(r.get("set") and not r.get("refused") for r in refs)
    if refs:
        # review m3: the names a value refers to and whether each is set — never what a
        # variable holds (settings_db.interpolated's contract: a view never expands)
        layers.append({"plane": "environment reference", "source": "${env:…} in the stored value",
                       "names": [{"name": r.get("name"), "set": bool(r.get("set")),
                                  **({"refused": r["refused"]} if r.get("refused") else {})} for r in refs]})
    stored_secrets = (row or {}).get("secret_refs") or []
    if stored_secrets:                          # H272: names only, as above
        layers.append({"plane": "stored secret", "source": "{{secret:…}} in the stored value",
                       "names": stored_secrets})
    managed = (row or {}).get("managed")
    # an invalid pin is never applied, but the last valid one stays in force: then the
    # managed plane still supplies what every reader gets
    applied = False
    if isinstance(managed, Mapping):
        kept, invalid = managed.get("kept"), managed.get("invalid")
        applied = not invalid or bool(kept)
        note = {"memory": KEPT_PIN, "record": RECORDED_PIN}.get(kept, UNAPPLIED_PIN if invalid else "")
        layers.append({"plane": "managed", "source": managed.get("source"),
                       "leaves": managed.get("leaves") or [], "applies": applied,
                       **({"invalid": invalid} if invalid else {}), **({"note": note} if note else {})})
    overlay = (row or {}).get("overlay")
    if overlay:
        layers.append({"plane": "posture", "source": overlay, "value": _masked(row.get("in_effect"), secret)})
    # which plane supplied what a reader gets
    if applied:
        supplied = "managed"
    elif overlay:
        supplied = "posture"
    elif expands:
        supplied = "environment reference"
    elif found and (spec is None or not settings_db._same_value(stored, spec.get("value"))):
        supplied = "store"
    else:
        supplied = "default"
    # the value as a view shows it: the pin applied or the posture's, references as written
    # (readers get them expanded; ``expands`` says so)
    shown = (row.get("in_effect") if overlay else row.get("value")) if row is not None else (spec or {}).get("value")
    result = {"name": f"{category}.{key}", "kind": "setting", "value": _masked(shown, secret),
              "supplied_by": supplied, "layers": layers, "secret": secret, "purpose": (spec or {}).get("label") or ""}
    if expands and supplied != "posture":
        result["expands"] = True
    if overlay:                         # what the owner saved, back in effect with the posture off
        result["saved"] = _masked(row.get("value"), secret)
    if row is not None:
        inside = _in_safe_mode(category, key, row, secret)
        if inside is not None:
            result["safe_mode"] = inside
    return result


def _in_safe_mode(category: str, key: str, row: Mapping[str, Any], secret: bool) -> dict[str, Any] | None:
    """What a hub started in safe mode uses instead of the value in effect (H490), or None when it
    uses the same: ``{"value": …}``, ``{"left_out": True}`` for a setting it does not read, and
    ``{}`` when a reference supplies the value, which a view does not show."""
    from agents.core import safe_mode, settings_db

    if not row.get("overlay") and f"{category}.{key}" not in {
            *safe_mode.FORCED_SETTINGS, *safe_mode.UNSEEDED_SETTINGS, *safe_mode.ABSENT_SETTINGS}:
        return None                             # nothing else changes, and a map asks for many
    used = settings_db.get_value(category, key, row.get("value"))
    # safe mode turns the posture off: what counts there is the saved value (a pin beats both)
    base = settings_db._interpolated(category, key, row.get("value")) if row.get("overlay") else used
    present, inside = safe_mode.served(f"{category}.{key}", base)
    if not present:
        return {"left_out": True} if used not in (None, {}) else None
    if inside == used:
        return None
    if base != row.get("value") and inside != base:
        return {}
    return {"value": _masked(row.get("value") if inside == base else inside, secret)}


def explain_env(name: str, environ: Mapping[str, str]) -> dict[str, Any] | None:
    """The layers behind one environment variable — set or unset in each, never a value."""
    from agents.core import env_alias, env_registry
    from agents.core import env_provenance as ep

    canonical = env_registry.canonical(name)
    entry = env_registry.entries().get(canonical or "", {})
    if canonical is None and not name.startswith(env_registry.HUB_PREFIXES):
        return None
    spellings = [canonical or name, *entry.get("aliases", [])]
    keys = {env_alias.canonical(s) for s in spellings}
    table, _names = env_surface(environ)
    hit = next((table[k] for k in keys if k in table), None)
    layers: list[dict[str, Any]] = []
    if entry.get("default") is not None and entry.get("type") != "credential":
        layers.append({"plane": "default", "source": "the reader's shipped default", "value": entry["default"]})
    for layer in (ep.USER_ENV, ep.REPO_ENV, ep.PROCESS):
        shadowed = bool(hit and layer in (hit.get("shadowed") or []))
        if hit and (hit.get("layer") == layer or shadowed):
            layers.append({"plane": ep.LABELS.get(layer, layer), "set": True, "applies": hit.get("layer") == layer})
    managed = _managed_env_keys(environ)
    pinned = bool(keys & managed)
    if pinned:
        layers.append({"plane": ep.LABELS.get(ep.MANAGED, ep.MANAGED), "set": True, "applies": True})
    supplied = (ep.LABELS.get(ep.MANAGED) if pinned else
                ep.LABELS.get(hit["layer"], hit["layer"]) if hit else ("default" if layers else "unset"))
    return {"name": canonical or _plain(name), "kind": "environment", "set": bool(hit) or pinned,
            "supplied_by": supplied, "layers": layers, "type": entry.get("type"),
            "purpose": entry.get("purpose") or "", "default_rule": entry.get("default_rule") or "",
            "applies": dict(entry.get("applies") or {}), "known": canonical is not None}


def env_surface(environ: Mapping[str, str]) -> tuple[dict, list[str]]:
    """``(the provenance table, every name the .env files and the environment set)`` for
    *environ*, as the hub's load would see them (a profile reads its own .env only; H689b).
    Names and layers only: no value is read into the result."""
    from agents.core import env_provenance as ep
    from agents.core.paths import user_home

    profile_env = ep.profile_env_file(environ)
    if profile_env is not None:
        files = [profile_env]
        table = ep.derive(None, profile_env, environ)
    else:
        def home_env(merged):
            home = user_home(merged)
            return home / ".env" if home is not None else None

        files = [ep.REPO_ENV_FILE, home_env(ep.after_repo_layer(ep.REPO_ENV_FILE, environ))]
        table = ep.derive(ep.REPO_ENV_FILE, home_env, environ)
    names = list(environ)
    for path in files:
        if path is not None and ep.is_file_or_fifo(path) and not ep.is_fifo(path):
            names += ep.env_file_keys(path)
    return table, names


def _managed_env_keys(environ: Mapping[str, str]) -> set[str]:
    """The names the administrator's managed .env pins, read through ``managed_scope`` and
    its owner/permission checks (review m4); nothing when that layer cannot be trusted."""
    from agents.core import managed_scope

    try:
        return set(managed_scope.scope(environ).env)
    except Exception:  # noqa: BLE001 — an unreadable managed scope pins nothing here
        return set()


def _plain(name: str, width: int = 128) -> str:
    """A user-typed name made safe to print (no control characters, bounded)."""
    text = "".join(ch if ch.isprintable() else "?" for ch in str(name))
    return text if len(text) <= width else text[:width] + "…"


def explain_agent(agent_id: str, field: str) -> dict[str, Any] | None:
    """An agent's field as the registry (agents.yaml under the owner's roster) declares it, the
    administrator's pin over it (H498), and H260's own model and switch (``llm.agent_overrides``)."""
    from agents.core import agent_overrides, managed_agents, settings_db
    from agents.core.config import JarvisConfig

    if field not in (*AGENT_FIELDS, "enabled"):
        return None
    config = JarvisConfig()
    agent = config.agents.get(agent_id)
    if agent is None:
        return None
    value = True if field == "enabled" else getattr(agent, field, None)
    layers = [{"plane": "agents.yaml", "source": str(config.path), "value": value}]
    answer = {"name": f"agents.{agent_id}.{field}", "kind": "agent", "value": value,
              "supplied_by": "agents.yaml", "layers": layers}
    pin = config.pinned.get(agent_id) or {}
    if field in pin.get("before", {}):
        layers[0]["value"] = pin["before"][field]
        kept = managed_agents.kept(agent_id)
        record = kept.get(field)
        if record is not None and record.referenced:       # the administrator's variable: not shown
            answer["value"] = value = MASK
        layers.append({"plane": "managed", "source": pin["source"], "value": value,
                       **({"note": RECORDED_PIN if record is not None else KEPT_PIN} if field in kept else {})})
        answer["supplied_by"] = "managed"
    if field not in ("enabled", "model"):
        return answer
    try:
        entry = agent_overrides.parse(settings_db.get_value(agent_overrides.CATEGORY, agent_overrides.KEY, {})
                                      ).get(agent_id, {})
    except agent_overrides.AgentOverrideError as exc:
        return {**answer, "note": f"{agent_overrides.SETTING} is not valid ({exc}): only jarvis answers, on "
                                  "local models, until it is corrected"}

    def own(place: dict) -> Any:
        found = place.get(field)
        return f"{found['provider']}:{found['model']}" if field == "model" and found else found

    if (saved := own(entry)) is not None:
        layers.append({"plane": "settings", "source": agent_overrides.SETTING, "value": saved})
        answer.update(value=saved, supplied_by="settings")
    here = {name: own(place) for name, place in entry.get("channels", {}).items() if own(place) is not None}
    if here:
        answer["note"] = "set for one surface: " + ", ".join(f"{name}: {value}" for name, value in here.items())
    return answer


def explain(name: str, environ: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """The effective value of *name* and the plane that supplied it; None when no plane
    knows the name."""
    from agents.core import env_registry

    environ = {} if environ is None else environ
    if not isinstance(name, str) or not name or len(name) > 512:
        return None
    if name.startswith("agents."):
        # review m2: a declared or stored setting of the `agents` category comes first
        from agents.core import settings_db

        category, _, key = name.partition(".")
        if (category, key) in settings_db._SPEC or any(
                r["key"] == key for r in settings_db.get_category(category)):
            return explain_setting(category, key)
        parts = name.split(".")
        return explain_agent(parts[1], parts[2]) if len(parts) == 3 else None
    if "." not in name and (env_registry.canonical(name) is not None
                            or name.startswith(env_registry.HUB_PREFIXES)):
        return explain_env(name, environ)
    category, _, key = name.partition(".")
    return explain_setting(category, key) if key else None


__all__ = ["AGENT_FIELDS", "KEPT_PIN", "MASK", "UNAPPLIED_PIN", "env_surface", "explain", "explain_agent",
           "explain_env", "explain_setting"]
