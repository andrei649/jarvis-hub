"""Offline, names-only credential inventory for the declared Integrations catalog."""

from __future__ import annotations

from agents.core import env_alias, integrations_catalog, managed_scope
from agents.core import env_provenance as ep
from agents.core.config_resolve import env_surface
from agents.core.env_config import in_use
from agents.core.paths import data_root, profile_error, profile_name, user_home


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


def run(ns, ctx) -> int:
    """Report presence and precedence; never open a credential store or test a key."""
    if profile_error(ctx.environ):
        ctx.err.write("invalid profile\n")
        return 2
    try:
        table, _names = env_surface(ctx.environ)
        managed_state = managed_scope.scope(ctx.environ)
        managed = set(managed_state.env)
        try:
            (data_root(ctx.environ) / "security" / "secrets.enc").lstat()
            store_exists = True
        except FileNotFoundError:
            store_exists = False
        unavailable = _unreadable_env(ctx.environ) or bool(managed_state.problems)
    except Exception:  # noqa: BLE001 — offline inspection must fail closed without echoing file contents
        ctx.err.write("credential sources unavailable\n")
        return 5
    try:
        catalog = integrations_catalog.entries()
        readers = integrations_catalog.readers(catalog)
    except Exception:  # noqa: BLE001 — catalog errors cannot prove readiness
        ctx.err.write("credential catalog unavailable\n")
        return 5

    profile = profile_name(ctx.environ) or "default"
    selected = f"-p {profile} " if profile != "default" else ""
    destination, path_command = integrations_catalog.env_file_hint(ctx.environ)
    tools = []
    for entry in catalog:
        keys = []
        for name in entry.keys:
            canonical = env_alias.canonical(name)
            hit = table.get(canonical)
            pinned = canonical in managed or name in managed
            try:
                value = in_use(name, ep.hub_value(name, ctx.environ))    # H272: a name without a value is not a key
                unknown = False
            except Exception:  # noqa: BLE001 — no error detail can leave this names-only view
                value = None
                unknown = True
            layer = ep.MANAGED if pinned else hit["layer"] if hit else None
            nonblank = bool(value and value.strip())
            source = ep.LABELS.get(layer, layer) if nonblank else None
            shadowed = ([hit["layer"]] if pinned and hit else []) + (hit or {}).get("shadowed", [])
            key = {"name": name, "source": source,
                   "also_set_in": list(dict.fromkeys(ep.LABELS.get(item, item) for item in shadowed)),
                   "shared_with": [other for other in readers.get(name, []) if other != entry.id]}
            if unknown or (value is None and layer is not None) or (nonblank and layer is None):
                key["unavailable"] = True
            elif layer and not nonblank:
                key["blocked_by"] = f"{ep.LABELS.get(layer, layer)} (blank)"
            keys.append(key)
        effective = next((key["name"] for key in keys if key["source"]), None)
        present = effective is not None
        status = ("present" if present else "unavailable" if store_exists or unavailable or
                  any(key.get("unavailable") for key in keys) else "missing")
        absent = [key["name"] for key in keys if not key["source"]]
        setup = ("" if present else
                 f"Set {' or '.join(absent)} in the {destination} (find it with `{path_command}`), "
                 "or use Integrations in the running hub. Restart the hub after editing .env.")
        blocked = next((key for key in keys if key.get("blocked_by")), None)
        if blocked and not present:
            if blocked["blocked_by"] == ep.LABELS[ep.MANAGED] + " (blank)":
                setup = f"Ask your administrator to fill {blocked['name']}. A managed pin overrides other sources."
            else:
                setup = f"Unset or fill {blocked['name']} in {blocked['blocked_by']}. " + setup
        if status == "unavailable":
            setup = "Some credential sources could not be inspected offline. " + setup
        tools.append({"id": entry.id, "tool": entry.display_name, "kind": entry.kind,
                      "status": status, "effective_key": effective, "keys": keys, "setup": setup})

    if ns.set:
        tools = [row for row in tools if row["status"] == "present"]
    if ns.json:
        ctx.dump({"profile": profile, "scope": "declared integrations, presence only, no live check",
                  "tools": tools})
        return 0
    ctx.say(f"Credential presence for {profile} (offline, no live check)")
    for row in tools:
        match = f" — offline match using {row['effective_key']}" if row["effective_key"] else ""
        ctx.say(f"  {row['status']}  {row['tool']} [{row['id']}]{match}")
        for key in row["keys"]:
            detail = key["source"] or key.get("blocked_by") or (
                "unavailable" if row["status"] == "unavailable" or key.get("unavailable") else "not found")
            if key["also_set_in"]:
                detail += ", overrides " + ", ".join(key["also_set_in"])
            if key["shared_with"]:
                detail += ", also read by " + ", ".join(key["shared_with"])
            ctx.say(f"    {key['name']} ({detail})")
        if row["setup"]:
            ctx.say(f"    {row['setup']}")
    # The other half (H008): presence is read here, acceptance only by asking the provider.
    ctx.say(f"To ask each provider whether its key works: nerva {selected}doctor --providers (needs the running hub)")
    return 0
