"""H269 — offline, names-only credential report: what each one unlocks, where it comes from, how
to set it (``credential_catalog``)."""

from __future__ import annotations

import json
import sqlite3
import stat
from dataclasses import replace

from agents.core import (
    credential_catalog,
    env_alias,
    integration_keys,
    integrations_catalog,
    managed_scope,
    owner_config,
    secret_refs,
    settings_db,
    settings_interpolation,
)
from agents.core import env_provenance as ep
from agents.core.config_resolve import env_surface
from agents.core.env_config import in_use, truthy
from agents.core.llm.key_pools import KEY_PREFIX
from agents.core.owner_config import KEY, SETTING, STORED_IN, shown_name
from agents.core.paths import data_root, profile_error, profile_name, user_home
from agents.core.security.secret_sources.leases import leasable_names


def _unreadable_env(environ) -> bool:
    """A file the hub would read exists, but its bounded parser cannot read it."""
    if ep.dotenv_disabled(environ):
        return False
    profile_env = ep.profile_env_file(environ)
    if profile_env is not None:
        files = [profile_env]
    else:
        merged = ep.after_repo_layer(ep.REPO_ENV_FILE, environ)
        home = user_home(merged)
        files = [ep.REPO_ENV_FILE]
        if not ep.dotenv_disabled(merged) and home is not None:
            files.append(home / ".env")
    for path in files:
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        parsed = ep._file_bindings(path)
        if parsed is None or parsed[1] is None:
            return True
    return False


STORE = STORED_IN[KEY]                     # "the encrypted key store"
SETTINGS = STORED_IN[SETTING]              # "the settings store"
SIGN_IN = "the saved sign-in"
ENCRYPTED = settings_db._ENC_PREFIX        # an encrypted settings value; what it holds is not read here


class _Places:
    """What each place outside the environment holds for this profile: names, never a value.

    The encrypted store is a list of names, each beside its own encrypted value: the names are
    read, no value is decrypted and no key of the store is used."""

    def __init__(self, environ, managed_state) -> None:
        self.environ, self.managed = environ, managed_state
        self.root = data_root(environ)
        self.sealed = not self._can_open()  # nothing that opens an encrypted value is there
        self.stored = self._stored()
        self.settings: dict | None = self._settings()
        held = self.stored or ()
        self.outside = any(name.startswith("h034.config.") for name in held)      # `nerva secrets`
        self.leasable = leasable_names() if self.outside else frozenset()
        self.storable = integration_keys._allowed_names()[0]

    def _can_open(self) -> bool:
        if (self.root / "security" / "secrets.enc.key").exists():
            return True
        try:
            return bool((ep.hub_value("JARVIS_SECRET_KEY", self.environ) or "").strip())
        except Exception:  # noqa: BLE001 — a name that cannot be resolved opens nothing
            return False

    def _stored(self) -> frozenset[str] | None:
        """The names in the store; empty without a store, None when it cannot be read."""
        path = self.root / "security" / "secrets.enc"
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                return None
            held = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return frozenset()
        except (OSError, ValueError):
            return None
        if not isinstance(held, dict):
            return None
        return frozenset(held)

    def _settings(self) -> dict | None:
        path = self.root / "settings.db"
        if not path.exists():
            return {}
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
            try:
                rows = conn.execute("SELECT category, key, value FROM settings").fetchall()
            finally:
                conn.close()
            return {f"{category}.{key}": json.loads(value) for category, key, value in rows}
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return None

    def holds(self, name: str) -> bool:
        """Whether the store has a copy of the variable *name* that a start would use."""
        return bool(self.stored) and integration_keys.KEY_PREFIX + name in self.stored and name in self.storable

    def pooled(self, provider: str) -> bool:
        return any(name.startswith(f"{KEY_PREFIX}{provider}.") for name in self.stored or ())

    def signed_in(self, service: str) -> bool:
        return (self.root / "tokens" / f"{service}_token.json").is_file()

    def setting(self, name: str) -> dict:
        """The key row of a credential kept in the settings store."""
        category, key = name.split(".", 1)
        row = {"name": name, "source": None, "also_set_in": []}
        pinned = (getattr(self.managed, "settings", None) or {}).get(category, {})
        if key in pinned:
            if str(pinned[key] or "").strip():
                return {**row, "source": ep.LABELS[ep.MANAGED]}
            return {**row, "blocked_by": f"{ep.LABELS[ep.MANAGED]} (blank)"}
        if self.settings is None:
            return {**row, "unavailable": True}
        value = self.settings.get(name)
        if not isinstance(value, str) or not value.strip():
            return row
        if value.startswith(ENCRYPTED) and self.sealed:
            return {**row, "unavailable": True, "sealed": True}
        named = [*settings_interpolation.references(value), *({"name": n} for n in secret_refs.names(value))]
        if named:           # what a reference stands for is the running hub's to say
            return {**row, "unavailable": True, "refers_to": [ref["name"] for ref in named]}
        return {**row, "source": SETTINGS}


def _variable(name: str, table: dict, managed: set, environ, places: _Places) -> dict:
    """The key row of a credential a variable holds, in the order the hub reads the places."""
    canonical = env_alias.canonical(name)
    hit = table.get(canonical)
    pinned = canonical in managed or name in managed
    try:
        value = in_use(name, ep.hub_value(name, environ))    # H272: a name without a value is not a key
        unknown = False
    except Exception:  # noqa: BLE001 — no error detail can leave this names-only view
        value = None
        unknown = True
    layer = ep.MANAGED if pinned else hit["layer"] if hit else None
    nonblank = bool(value and value.strip())
    shadowed = ([hit["layer"]] if pinned and hit else []) + (hit or {}).get("shadowed", [])
    also = list(dict.fromkeys(ep.LABELS.get(item, item) for item in shadowed))
    row = {"name": shown_name(name), "source": ep.LABELS.get(layer, layer) if nonblank else None, "also_set_in": also}
    stored = places.holds(name)
    if nonblank and stored:
        also.append(STORE)
    if unknown or (value is None and layer is not None) or (nonblank and layer is None):
        row["unavailable"] = True
    elif stored and not nonblank and not pinned:            # a blank line leaves the stored key in use
        row.update({"unavailable": True, "sealed": True} if places.sealed else {"source": STORE})
    elif layer and not nonblank:
        row["blocked_by"] = f"{ep.LABELS.get(layer, layer)} (blank)"
    if places.outside and name in places.leasable:
        row["outside"] = True
        if row["source"] is None:
            row["unavailable"] = True
    if row["source"] and layer and (note := ep.note_for(canonical, layer)):
        row["note"] = note
    return row


def _switch(name: str, environ) -> str:
    try:
        return ep.hub_value(name, environ) or ""
    except Exception:  # noqa: BLE001 — a switch that cannot be read is left out of this view
        return ""


class _Steps:
    """How to set a name without a running hub, for the profile the report is about."""

    def __init__(self, environ, selected: str) -> None:
        self.nerva = f"nerva {selected}"
        self.for_profile = (f" (for this profile, with JARVIS_PROFILE={profile_name(environ)} in its environment)"
                            if selected else "")
        self.destination, self.path_command = integrations_catalog.env_file_hint(environ)

    def to_set(self, name: str) -> str:
        shown = shown_name(name) if "." not in name else name
        try:
            target = owner_config.resolve(name)
        except owner_config.Refused:
            canonical = env_alias.canonical(name)
            if canonical in ep.READ_BEFORE_LOAD or canonical in ep.FROM_PROCESS_ONLY:
                return (f"Set {shown} in the process environment that starts the hub (the shell, service or "
                        "container), then restart it. The hub reads this one before it opens any file.")
            return (f"Add a line for {shown} to the {self.destination} with a text editor (`{self.path_command}` "
                    "names the file), then restart the hub.")
        if target.applies == owner_config.RESTART:
            then = ". Then restart the hub."
        else:
            then = f"; a running hub takes it with `{self.nerva}config reload`."
        step = (f"Run `{self.nerva}config set {shown}`: it asks without showing what you type, keeps it in "
                f"{STORED_IN[target.lane]} and needs no running hub{then}")
        if target.lane == KEY:
            step += (f" Or add a line to the {self.destination} (`{self.path_command}` names the file) and restart "
                     "the hub; that line wins over a stored key.")
        return step


def _setup(row, keys: list[dict], status: str, steps: _Steps, places: _Places) -> str:
    """What the owner does next, "" when nothing is left to do."""
    if status == "present":
        return ""
    if row.caution:
        return f"Nothing to do: {row.unset}. {row.caution}. {steps.to_set(row.names[0])}"
    if row.id == "hub.hermes-bridge-token" or row.affects == ("nothing",):
        return f"Nothing to do: {row.unset}."
    if row.id in ("hub.admin-token", "hub.user-token"):
        tier, verb = ("admin", "rotate") if row.id == "hub.admin-token" else ("user", "issue")
        return (f"Nothing to do on this computer: {row.unset}. `python scripts/token_recover.py {verb} {tier}` "
                f"issues one with the hub stopped or running{steps.for_profile}.")
    absent = [(name, key) for name, key in zip(row.names, keys, strict=True) if not key["source"]]
    said = []
    if getattr(places.managed, "problems", None):
        said.append("The administrator's configuration cannot be read, so nothing can be saved until it is fixed "
                    "(`nerva config managed` names the file).")
    if places.stored is None:
        said.append("The encrypted key store cannot be read, so a key kept there would not show here.")
    if any(key.get("sealed") for _name, key in absent):
        said.append("A stored copy is there, but the key that opens the store is not: put back "
                    "security/secrets.enc.key or NERVA_SECRET_KEY from a backup, or set the key again.")
    if any(key.get("outside") for _name, key in absent):
        said.append(f"It may come from a source outside Nerva: `{steps.nerva}secrets list` says so.")
    refers = [ref for _name, key in absent for ref in key.get("refers_to", ())]
    if refers:
        said.append(f"The setting names {', '.join(refers)}: check that it is set where the hub runs.")
    if status == "unavailable" and not said:
        said.append("Some credential sources could not be inspected offline.")
    pinned = ep.LABELS[ep.MANAGED] + " (blank)"
    for _name, key in absent:
        if key.get("blocked_by") == pinned:
            said.append(f"Ask your administrator to fill {key['name']}. A managed pin overrides other sources.")
        elif key.get("blocked_by"):
            said.append(f"Unset or fill {key['name']} in {key['blocked_by']}.")
    if row.unset:
        said.append(f"Optional: {row.unset}.")
    if not any(key.get("blocked_by") == pinned for _name, key in absent):
        said += [steps.to_set(name) for name, _key in (absent if row.every else absent[:1])]
        if not row.every and len(absent) > 1:
            said.append(f"{' or '.join(key['name'] for _name, key in absent[1:])} works in its place.")
    if row.sign_in:
        said.append(f"Signing in to {row.sign_in.capitalize()} in the running hub's Accounts supplies it too.")
    return " ".join(said)


def run(ns, ctx) -> int:
    """Report what each credential unlocks, whether it is set, and where from. No value is
    decrypted, printed or tested, and nothing is written or asked of a hub."""
    if profile_error(ctx.environ):
        ctx.err.write("invalid profile\n")
        return 2
    try:
        table, _names = env_surface(ctx.environ)
        managed_state = managed_scope.scope(ctx.environ)
        managed = set(managed_state.env)
        places = _Places(ctx.environ, managed_state)
        unavailable = _unreadable_env(ctx.environ) or bool(managed_state.problems)
    except Exception:  # noqa: BLE001 — offline inspection must fail closed without echoing file contents
        ctx.err.write("credential sources unavailable\n")
        return 5
    try:
        catalog = credential_catalog.entries()
        readers = credential_catalog.readers(catalog)
    except Exception:  # noqa: BLE001 — catalog errors cannot prove readiness
        ctx.err.write("credential catalog unavailable\n")
        return 5

    profile = profile_name(ctx.environ) or "default"
    selected = f"-p {profile} " if profile != "default" else ""
    steps = _Steps(ctx.environ, selected)
    found = {name: places.setting(name) if "." in name else _variable(name, table, managed, ctx.environ, places)
             for name in readers}
    credentials = []
    for entry in catalog:
        if entry.needed_by and truthy(_switch(entry.needed_by, ctx.environ)):
            entry = replace(entry, unset="", caution="")
        keys = [{**found[name], "shared_with": [other for other in readers[name] if other != entry.id]}
                for name in entry.names]
        used = [key for key in keys if key["source"]]
        effective = used[0]["name"] if used and (not entry.every or len(used) == len(keys)) else None
        source = " and ".join(dict.fromkeys(key["source"] for key in used)) if effective else None
        if not effective and entry.pool:
            several = _variable(f"{entry.names[0]}S", table, managed, ctx.environ, places)
            source = (f"{several['source']} ({several['name']})" if several["source"] else
                      f"{STORE} (key pool)" if places.pooled(entry.pool) and not places.sealed else None)
        if not effective and entry.sign_in and places.signed_in(entry.sign_in):
            source = SIGN_IN
        unsure = unavailable or any(key.get("unavailable") for key in keys) or (
            places.stored is None and any(name in places.storable for name in entry.names))
        status = ("present" if source else "unavailable" if unsure else "not_required" if entry.unset else "missing")
        credentials.append({
            "id": entry.id, "tool": entry.title, "kind": entry.kind, "status": status, "source": source,
            "affects": list(entry.affects), "tools": list(entry.tools), "plugin": entry.plugin or None,
            "effective_key": effective, "keys": keys, "setup": _setup(entry, keys, status, steps, places)})

    if ns.set:
        credentials = [row for row in credentials if row["status"] == "present"]
    if ns.json:
        ctx.dump({"profile": profile, "scope": "declared credentials, presence only, no live check",
                  "tools": credentials})
        return 0
    ctx.say(f"Credential presence for {profile} (offline, no live check)")
    for row in credentials:
        match = f" — offline match using {row['effective_key']}" if row["effective_key"] else (
            f" — {row['source']}" if row["source"] else "")
        ctx.say(f"  {row['status'].replace('_', ' ')}  {row['tool']} [{row['id']}]{match}")
        named = ", ".join([*row["tools"], *([f"the plugin {row['plugin']}"] if row["plugin"] else [])])
        ctx.say(f"    affects: {named + ' — ' if named else ''}{'; '.join(row['affects'])}")
        for key in row["keys"]:
            detail = key["source"] or key.get("blocked_by") or (
                "unavailable" if row["status"] == "unavailable" or key.get("unavailable") else "not found")
            if key["also_set_in"]:
                detail += ", overrides " + ", ".join(key["also_set_in"])
            if key["shared_with"]:
                detail += ", also read by " + ", ".join(key["shared_with"])
            ctx.say(f"    {key['name']} ({detail})")
            if key.get("note"):
                ctx.say(f"      {key['note']}")
        if row["setup"]:
            ctx.say(f"    {row['setup']}")
    if places.outside:
        ctx.say(f"A name kept in a source outside Nerva is read from there first: nerva {selected}secrets list")
    # The other half (H008): presence is read here, acceptance only by asking the provider.
    ctx.say(f"To ask each provider whether its key works: nerva {selected}doctor --providers (needs the running hub)")
    return 0
